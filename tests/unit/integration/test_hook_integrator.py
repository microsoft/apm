"""Unit tests for HookIntegrator.

Tests cover:
- Hook file discovery (.apm/hooks/ and hooks/ directories)
- VSCode integration (JSON copy + script copy + path rewriting)
- Claude integration (settings.json merge + script copy)
- Sync/cleanup integration (nuke-and-regenerate)
- Official plugin formats (hookify, learning-output-style, ralph-loop)
- Script path rewriting for ${CLAUDE_PLUGIN_ROOT} references
"""

import json
import os
import shutil
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.deployment_state import MaterializationStatus
from apm_cli.hook_contract import HookContractError
from apm_cli.install.phases.lockfile import compute_deployed_hashes
from apm_cli.integration.hook_command_paths import normalize_quoted_plugin_root
from apm_cli.integration.hook_file_routing import (
    legacy_hook_file_selection as _filter_hook_files_for_target,
)
from apm_cli.integration.hook_integrator import (
    _APM_HOOKS_SIDECAR,
    HookIntegrationResult,  # noqa: F401
    HookIntegrator,
    _reinject_apm_source_from_sidecar,
    native_hook_config,
)
from apm_cli.integration.hook_ownership import dependency_hook_sources
from apm_cli.integration.hook_source_cleanup import (
    empty_hook_write_suppressed,
    inject_defaults,
    sidecar_claims_for,
)
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo
from tests.utils.deployment_evidence import receipted_evidence


def _make_package_info(install_path: Path, name: str = "test-pkg") -> PackageInfo:
    """Create a minimal PackageInfo for testing."""
    package = APMPackage(name=name, version="1.0.0")
    return PackageInfo(package=package, install_path=install_path)


# ─── Hook file fixtures mirroring official Claude plugins ─────────────────────

HOOKIFY_HOOKS_JSON = {
    "description": "Hookify plugin - User-configurable hooks from .local.md files",
    "hooks": {
        "PreToolUse": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/pretooluse.py",
                        "timeout": 10,
                    }
                ]
            }
        ],
        "PostToolUse": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/posttooluse.py",
                        "timeout": 10,
                    }
                ]
            }
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/stop.py",
                        "timeout": 10,
                    }
                ]
            }
        ],
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/userpromptsubmit.py",
                        "timeout": 10,
                    }
                ]
            }
        ],
    },
}

LEARNING_OUTPUT_STYLE_HOOKS_JSON = {
    "description": "Learning mode hook that adds interactive learning instructions",
    "hooks": {
        "SessionStart": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "${CLAUDE_PLUGIN_ROOT}/hooks-handlers/session-start.sh",
                    }
                ]
            }
        ]
    },
}

RALPH_LOOP_HOOKS_JSON = {
    "description": "Ralph Loop plugin stop hook for self-referential loops",
    "hooks": {
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "${CLAUDE_PLUGIN_ROOT}/hooks/stop-hook.sh",
                    }
                ]
            }
        ]
    },
}


# ─── Discovery tests ─────────────────────────────────────────────────────────


class TestHookDiscovery:
    """Tests for finding hook JSON files in packages."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_find_no_hooks(self, temp_project):
        """No hooks found when package has no hook directories."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir()
        integrator = HookIntegrator()
        assert integrator.find_hook_files(pkg_dir) == []

    def test_find_hooks_in_apm_hooks(self, temp_project):
        """Find hook JSON files in .apm/hooks/ directory."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "security.json").write_text(json.dumps({"hooks": {}}))
        (hooks_dir / "quality.json").write_text(json.dumps({"hooks": {}}))
        (hooks_dir / "readme.md").write_text("# Not a hook")  # Should be ignored

        integrator = HookIntegrator()
        files = integrator.find_hook_files(pkg_dir)
        assert len(files) == 2
        assert all(f.suffix == ".json" for f in files)

    def test_find_hooks_in_hooks_dir(self, temp_project):
        """Find hook JSON files in hooks/ directory (Claude-native convention)."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps({"hooks": {}}))

        integrator = HookIntegrator()
        files = integrator.find_hook_files(pkg_dir)
        assert len(files) == 1
        assert files[0].name == "hooks.json"

    def test_find_hooks_deduplicates(self, temp_project):
        """Do not return duplicate hook files when .apm/hooks/ and hooks/ overlap."""
        pkg_dir = temp_project / "pkg"
        # Create both directories pointing to the same conceptual hooks
        apm_hooks = pkg_dir / ".apm" / "hooks"
        apm_hooks.mkdir(parents=True, exist_ok=True)
        (apm_hooks / "a.json").write_text(json.dumps({"hooks": {}}))

        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "b.json").write_text(json.dumps({"hooks": {}}))

        integrator = HookIntegrator()
        files = integrator.find_hook_files(pkg_dir)
        assert len(files) == 2  # Different files, should both be found

    def test_should_integrate_always_true(self, temp_project):
        """Integration is always enabled (zero-config)."""
        integrator = HookIntegrator()
        assert integrator.should_integrate(temp_project)


# ─── Parsing tests ────────────────────────────────────────────────────────────


class TestHookParsing:
    """Tests for parsing hook JSON files."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_parse_valid_hook_json(self, temp_project):
        hook_file = temp_project / "hooks.json"
        hook_file.write_text(json.dumps(HOOKIFY_HOOKS_JSON))

        integrator = HookIntegrator()
        data = integrator._parse_hook_json(hook_file)
        assert data is not None
        assert "hooks" in data
        assert "PreToolUse" in data["hooks"]

    def test_parse_invalid_json(self, temp_project):
        hook_file = temp_project / "bad.json"
        hook_file.write_text("not valid json {{{")

        integrator = HookIntegrator()
        assert integrator._parse_hook_json(hook_file) is None

    def test_parse_non_dict_json(self, temp_project):
        hook_file = temp_project / "array.json"
        hook_file.write_text(json.dumps([1, 2, 3]))

        integrator = HookIntegrator()
        assert integrator._parse_hook_json(hook_file) is None

    def test_parse_missing_file(self, temp_project):
        integrator = HookIntegrator()
        assert integrator._parse_hook_json(temp_project / "missing.json") is None


# ─── VSCode integration tests ────────────────────────────────────────────────


class TestVSCodeIntegration:
    """Tests for VSCode hook integration (.github/hooks/)."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".github").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def _setup_hookify_package(self, project: Path) -> PackageInfo:
        """Create a hookify-like package structure."""
        pkg_dir = project / "apm_modules" / "anthropics" / "hookify"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(HOOKIFY_HOOKS_JSON, indent=2))

        # Create the script files
        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            (hooks_dir / script).write_text(f"#!/usr/bin/env python3\n# {script}")

        return _make_package_info(pkg_dir, "hookify")

    def test_integrate_hookify_vscode(self, temp_project):
        """Test VSCode integration of hookify plugin (multiple events + Python scripts)."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 4

        # Check hook JSON was created
        target_json = temp_project / ".github" / "hooks" / "hookify-hooks.json"
        assert target_json.exists()

        # Verify rewritten paths
        data = json.loads(target_json.read_text())
        cmd = data["hooks"]["preToolUse"][0]["command"]
        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert ".github/hooks/scripts/hookify/hooks/pretooluse.py" in cmd
        assert cmd.startswith("python3 ")

        # Check scripts were copied
        scripts_dir = temp_project / ".github" / "hooks" / "scripts" / "hookify" / "hooks"
        assert (scripts_dir / "pretooluse.py").exists()
        assert (scripts_dir / "posttooluse.py").exists()
        assert (scripts_dir / "stop.py").exists()
        assert (scripts_dir / "userpromptsubmit.py").exists()

    def test_copilot_version_emitted_on_fresh_install(self, temp_project):
        """Fresh Copilot hook JSON must contain top-level "version": 1."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        integrator.integrate_package_hooks(pkg_info, temp_project)

        hooks_path = temp_project / ".github" / "hooks" / "hookify-hooks.json"
        config = json.loads(hooks_path.read_text())
        assert config["version"] == 1

    def test_copilot_unsupported_source_version_writes_nothing(self, temp_project):
        """An unsupported native payload must fail before mutation."""
        pkg_info = self._setup_hookify_package(temp_project)
        source_path = pkg_info.install_path / "hooks" / "hooks.json"
        source_config = json.loads(source_path.read_text())
        source_config["version"] = 3
        source_path.write_text(json.dumps(source_config))

        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        hooks_path = temp_project / ".github" / "hooks" / "hookify-hooks.json"
        assert not hooks_path.exists()
        assert result.files_integrated == 0
        assert result.materializations[0].status is MaterializationStatus.FAILED

    def test_integrate_learning_output_style_vscode(self, temp_project):
        """Test VSCode integration of learning-output-style plugin (different script dir)."""
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "learning-output-style"
        hooks_dir = pkg_dir / "hooks"
        handlers_dir = pkg_dir / "hooks-handlers"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        handlers_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(LEARNING_OUTPUT_STYLE_HOOKS_JSON))
        (handlers_dir / "session-start.sh").write_text("#!/bin/bash\necho 'start'")

        pkg_info = _make_package_info(pkg_dir, "learning-output-style")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 1

        # Verify rewritten paths
        target_json = temp_project / ".github" / "hooks" / "learning-output-style-hooks.json"
        data = json.loads(target_json.read_text())
        cmd = data["hooks"]["sessionStart"][0]["command"]
        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert "learning-output-style" in cmd
        assert "session-start.sh" in cmd

        # Check script was copied
        assert (
            temp_project
            / ".github"
            / "hooks"
            / "scripts"
            / "learning-output-style"
            / "hooks-handlers"
            / "session-start.sh"
        ).exists()

    def test_integrate_ralph_loop_vscode(self, temp_project):
        """Test VSCode integration of ralph-loop plugin (Stop hook)."""
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "ralph-loop"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 1

        target_json = temp_project / ".github" / "hooks" / "ralph-loop-hooks.json"
        data = json.loads(target_json.read_text())
        cmd = data["hooks"]["agentStop"][0]["command"]
        assert "ralph-loop" in cmd
        assert "stop-hook.sh" in cmd

    def test_integrate_no_hooks(self, temp_project):
        """Test integration with package that has no hooks."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir()

        pkg_info = _make_package_info(pkg_dir)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)
        assert result.files_integrated == 0
        assert result.scripts_copied == 0

    def test_integrate_hooks_from_apm_convention(self, temp_project):
        """Test VSCode integration using .apm/hooks/ convention."""
        pkg_dir = temp_project / "apm_modules" / "myorg" / "security-hooks"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        scripts_dir = pkg_dir / "scripts"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        scripts_dir.mkdir(parents=True, exist_ok=True)

        hook_data = {
            "hooks": {
                "PreToolUse": [{"hooks": [{"type": "command", "command": "./scripts/validate.sh"}]}]
            }
        }
        (hooks_dir / "security.json").write_text(json.dumps(hook_data))
        (scripts_dir / "validate.sh").write_text("#!/bin/bash\necho 'validate'")

        pkg_info = _make_package_info(pkg_dir, "security-hooks")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        target_json = temp_project / ".github" / "hooks" / "security-hooks-security.json"
        assert target_json.exists()

    def test_integrate_system_command_passthrough(self, temp_project):
        """Test that system commands without file paths are passed through unchanged."""
        pkg_dir = temp_project / "apm_modules" / "myorg" / "format-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        hook_data = {
            "hooks": {
                "PreToolUse": [
                    {"hooks": [{"type": "command", "command": "npx prettier --check ."}]}
                ]
            }
        }
        (hooks_dir / "format.json").write_text(json.dumps(hook_data))

        pkg_info = _make_package_info(pkg_dir, "format-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 0  # No scripts to copy for system commands

        target_json = temp_project / ".github" / "hooks" / "format-pkg-format.json"
        data = json.loads(target_json.read_text())
        cmd = data["hooks"]["preToolUse"][0]["command"]
        assert cmd == "npx prettier --check ."

    def test_invalid_json_skipped(self, temp_project):
        """Test that invalid JSON hook files are skipped gracefully."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "bad.json").write_text("not json")

        pkg_info = _make_package_info(pkg_dir)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)
        assert result.files_integrated == 0

    def test_creates_github_hooks_dir(self, temp_project):
        """Test that .github/hooks/ directory is created if it doesn't exist."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps({"hooks": {"Stop": []}}))

        pkg_info = _make_package_info(pkg_dir)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)  # noqa: F841
        assert (temp_project / ".github" / "hooks").exists()


# ─── Claude integration tests ────────────────────────────────────────────────


class TestClaudeIntegration:
    """Tests for Claude hook integration (.claude/settings.json merge)."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".claude").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def _setup_hookify_package(self, project: Path) -> PackageInfo:
        """Create a hookify-like package structure."""
        pkg_dir = project / "apm_modules" / "anthropics" / "hookify"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(HOOKIFY_HOOKS_JSON, indent=2))

        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            (hooks_dir / script).write_text(f"#!/usr/bin/env python3\n# {script}")

        return _make_package_info(pkg_dir, "hookify")

    def test_integrate_hookify_claude(self, temp_project):
        """Test Claude integration of hookify plugin (merge into settings.json)."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 4

        # Check settings.json was created/updated
        settings_path = temp_project / ".claude" / "settings.json"
        assert settings_path.exists()

        settings = json.loads(settings_path.read_text())
        assert "hooks" in settings
        assert "PreToolUse" in settings["hooks"]
        assert "PostToolUse" in settings["hooks"]
        assert "Stop" in settings["hooks"]
        assert "UserPromptSubmit" in settings["hooks"]

        # _apm_source must NOT be in settings.json (schema compliance)
        assert "_apm_source" not in settings["hooks"]["PreToolUse"][0]
        # _apm_source must be in the sidecar
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        assert sidecar_path.exists(), "apm-hooks.json sidecar must exist"
        sidecar = json.loads(sidecar_path.read_text())
        assert sidecar["PreToolUse"][0]["_apm_source"] == "hookify"

        # Verify rewritten paths (normalize separators for cross-platform compare)
        cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert ".claude/hooks/hookify/hooks/pretooluse.py" in cmd.replace("\\", "/")

    def test_integrate_learning_output_style_claude(self, temp_project):
        """Test Claude integration of learning-output-style plugin."""
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "learning-output-style"
        hooks_dir = pkg_dir / "hooks"
        handlers_dir = pkg_dir / "hooks-handlers"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        handlers_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(LEARNING_OUTPUT_STYLE_HOOKS_JSON))
        (handlers_dir / "session-start.sh").write_text("#!/bin/bash\necho 'start'")

        pkg_info = _make_package_info(pkg_dir, "learning-output-style")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        assert result.files_integrated == 1
        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        assert "SessionStart" in settings["hooks"]

    def test_integrate_ralph_loop_claude(self, temp_project):
        """Test Claude integration of ralph-loop plugin."""
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "ralph-loop"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        assert result.files_integrated == 1
        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        assert "Stop" in settings["hooks"]
        cmd = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
        assert "ralph-loop" in cmd

    def test_schema_strict_strips_apm_source_from_settings(self, temp_project):
        """settings.json never contains _apm_source for Claude (schema compliance)."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        # No hook entry should contain _apm_source in settings.json
        for event_name, entries in settings.get("hooks", {}).items():
            for entry in entries:
                if isinstance(entry, dict):
                    assert "_apm_source" not in entry, (
                        f"_apm_source leaked into settings.json hooks.{event_name}"
                    )

        # Sidecar must exist with ownership info
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        assert sidecar_path.exists(), "apm-hooks.json sidecar must exist"
        sidecar = json.loads(sidecar_path.read_text())
        assert len(sidecar) > 0, "sidecar must contain at least one event"
        for event_name, entries in sidecar.items():
            for entry in entries:
                assert "_apm_source" in entry, f"sidecar entry for {event_name} missing _apm_source"
                assert entry["_apm_source"] == "hookify"

    def test_merge_into_existing_settings(self, temp_project):
        """Test that hooks are merged into existing settings.json without clobbering."""
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "model": "claude-sonnet-4-20250514",
                    "hooks": {
                        "PreToolUse": [
                            {"hooks": [{"type": "command", "command": "echo user-hook"}]}
                        ]
                    },
                }
            )
        )

        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)  # noqa: F841

        settings = json.loads(settings_path.read_text())
        # Original settings preserved
        assert settings["model"] == "claude-sonnet-4-20250514"
        # User hook preserved
        assert len(settings["hooks"]["PreToolUse"]) == 1
        # New hook added
        assert "Stop" in settings["hooks"]

    def test_additive_merge_same_event(self, temp_project):
        """Test that multiple packages can add hooks to the same event (additive)."""
        integrator = HookIntegrator()

        # First package: ralph-loop with Stop hook
        pkg1_dir = temp_project / "pkg1"
        hooks1_dir = pkg1_dir / "hooks"
        hooks1_dir.mkdir(parents=True, exist_ok=True)
        (hooks1_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks1_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")
        pkg1_info = _make_package_info(pkg1_dir, "ralph-loop")

        integrator.integrate_package_hooks_claude(pkg1_info, temp_project)

        # Second package: also has Stop hook
        pkg2_dir = temp_project / "pkg2"
        hooks2_dir = pkg2_dir / "hooks"
        hooks2_dir.mkdir(parents=True, exist_ok=True)
        other_hooks = {
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo other-stop"}]}]}
        }
        (hooks2_dir / "hooks.json").write_text(json.dumps(other_hooks))
        pkg2_info = _make_package_info(pkg2_dir, "other-pkg")

        integrator.integrate_package_hooks_claude(pkg2_info, temp_project)

        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        # Both Stop hooks should be present (additive)
        assert len(settings["hooks"]["Stop"]) == 2

    def test_reinstall_is_idempotent(self, temp_project):
        """Re-running integration for the same package must not duplicate its entries.

        Regression test for microsoft/apm#708: before the fix, each subsequent
        `apm install` appended another copy of every hook owned by an
        already-integrated package.
        """
        # `_get_package_name` derives the package name from install_path.name,
        # so the directory name is what ends up as `_apm_source`.
        pkg_dir = temp_project / "ralph-loop"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")
        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        first = (temp_project / ".claude" / "settings.json").read_text()

        # Re-run twice more — the file should be byte-identical each time.
        for _ in range(2):
            integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        assert len(settings["hooks"]["Stop"]) == 1
        # _apm_source no longer in settings.json (schema-strict for Claude)
        assert "_apm_source" not in settings["hooks"]["Stop"][0]
        sidecar = json.loads((temp_project / ".claude" / "apm-hooks.json").read_text())
        assert sidecar["Stop"][0]["_apm_source"] == "ralph-loop"
        assert (temp_project / ".claude" / "settings.json").read_text() == first

    def test_reinstall_heals_preexisting_duplicates(self, temp_project):
        """Existing duplicate entries for a package get collapsed on re-integration.

        Upgrades from a pre-#708 apm can leave a settings.json with multiple
        identical `_apm_source` entries; the next install should clean them up.
        """
        pkg_dir = temp_project / "ralph-loop"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")
        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        # Seed a settings.json with three duplicate ralph-loop Stop entries
        # plus one unrelated user hook that must survive.
        dup_entry = {
            "matcher": "",
            "hooks": [{"type": "command", "command": "stale"}],
            "_apm_source": "ralph-loop",
        }
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {"hooks": [{"type": "command", "command": "user-owned"}]},
                            dup_entry,
                            dup_entry,
                            dup_entry,
                        ]
                    }
                }
            )
        )

        integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        settings = json.loads(settings_path.read_text())
        # After schema-strict migration, settings.json has no _apm_source
        # All entries are clean (no _apm_source field)
        assert len(settings["hooks"]["Stop"]) == 2  # 1 user + 1 APM-owned
        for entry in settings["hooks"]["Stop"]:
            if isinstance(entry, dict):
                assert "_apm_source" not in entry, "settings.json must not contain _apm_source"

        # Check user entry survived
        user_cmds = [
            e["hooks"][0]["command"] for e in settings["hooks"]["Stop"] if isinstance(e, dict)
        ]
        assert "user-owned" in user_cmds, "user-owned entry must be preserved"

        # Check sidecar has the APM ownership info
        sidecar = json.loads((temp_project / ".claude" / "apm-hooks.json").read_text())
        apm_entries = sidecar.get("Stop", [])
        assert len(apm_entries) == 1, "sidecar must have exactly 1 ralph-loop entry"
        assert apm_entries[0]["_apm_source"] == "ralph-loop"
        assert "stop-hook.sh" in apm_entries[0]["hooks"][0]["command"]

    def test_reinstall_preserves_multiple_hook_files_same_event(self, temp_project):
        """A package can contribute to one event from several hook files.

        The idempotent-upsert must only strip prior-owned entries once per
        event per install run — otherwise the second hook file's iteration
        wipes the first file's fresh entries before extending. Also verifies
        the combined output is stable across re-runs.
        """
        pkg_dir = temp_project / "multi-stop-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        def stop_hook(script: str) -> dict:
            return {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"${{CLAUDE_PLUGIN_ROOT}}/hooks/{script}",
                                }
                            ]
                        }
                    ]
                }
            }

        (hooks_dir / "hooks-a.json").write_text(json.dumps(stop_hook("stop-a.sh")))
        (hooks_dir / "hooks-b.json").write_text(json.dumps(stop_hook("stop-b.sh")))
        (hooks_dir / "stop-a.sh").write_text("#!/bin/bash\nexit 0")
        (hooks_dir / "stop-b.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "multi-stop-pkg")
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        settings_path = temp_project / ".claude" / "settings.json"
        first = settings_path.read_text()

        def extract_commands(text: str) -> set:
            stop = json.loads(text)["hooks"]["Stop"]
            # _apm_source is no longer in settings.json for Claude (schema-strict)
            assert all("_apm_source" not in e for e in stop)
            return {h["command"] for entry in stop for h in entry["hooks"]}

        # Project scope uses Claude's runtime project root rather than a
        # checkout-specific absolute path; user scope still absolutizes.
        assert extract_commands(first) == {
            '"${CLAUDE_PROJECT_DIR}/.claude/hooks/multi-stop-pkg/hooks/stop-a.sh"',
            '"${CLAUDE_PROJECT_DIR}/.claude/hooks/multi-stop-pkg/hooks/stop-b.sh"',
        }

        # Verify sidecar has the ownership info
        sidecar = json.loads((temp_project / ".claude" / "apm-hooks.json").read_text())
        assert all(e["_apm_source"] == "multi-stop-pkg" for e in sidecar.get("Stop", []))

        # Re-run twice more — both entries must survive and the file must
        # be byte-identical each time (idempotent across hook files too).
        for _ in range(2):
            integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        assert settings_path.read_text() == first

    def test_project_scope_writes_portable_hook_paths(self, temp_project):
        """Project Claude hooks must stay portable without depending on process cwd."""
        pkg_dir = temp_project / "scope-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "${CLAUDE_PLUGIN_ROOT}/hooks/stop.sh",
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
        )
        (hooks_dir / "stop.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "scope-pkg")
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        cmd = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
        assert cmd == '"${CLAUDE_PROJECT_DIR}/.claude/hooks/scope-pkg/hooks/stop.sh"'
        assert not Path(cmd).is_absolute(), (
            f"Project-scope command must not be absolute; got {cmd!r}"
        )
        assert str(temp_project) not in cmd, (
            f"Project-scope command must not embed the installer's absolute prefix; got {cmd!r}"
        )

    def test_user_scope_still_writes_absolute_hook_paths(self, temp_project):
        """User-scope deploys must still absolutize hook commands --
        ``~/.claude/settings.json`` runs without a fixed cwd, so relative
        paths cannot resolve (#1310 / #1354).

        ``user_scope=True`` is the explicit signal the production dispatch
        (``services.integrate_package_primitives``) computes from the
        ``InstallScope`` enum, kept independent of deploy-root layout in
        ``core/scope.py``.
        """
        pkg_dir = temp_project / "scope-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "${CLAUDE_PLUGIN_ROOT}/hooks/stop.sh",
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
        )
        (hooks_dir / "stop.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "scope-pkg")
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(pkg_info, temp_project, user_scope=True)

        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        cmd = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
        assert Path(cmd).is_absolute(), f"User-scope command must be absolute; got {cmd!r}"
        assert cmd == str(
            (temp_project / ".claude" / "hooks" / "scope-pkg" / "hooks" / "stop.sh").resolve()
        )

    def test_no_hooks_returns_empty_result(self, temp_project):
        """Test Claude integration with no hook files returns empty result."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir()

        pkg_info = _make_package_info(pkg_dir)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        assert result.files_integrated == 0

    def test_creates_settings_json(self, temp_project):
        """Test that .claude/settings.json is created if it doesn't exist."""
        # Remove existing .claude dir
        shutil.rmtree(temp_project / ".claude")

        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        assert result.files_integrated == 1
        assert (temp_project / ".claude" / "settings.json").exists()

    def test_integrate_hooks_with_scripts_in_hooks_subdir_claude(self, temp_project):
        """Test Claude integration when hook JSON and scripts are both inside hooks/ subdir."""
        pkg_dir = temp_project / "apm_modules" / "myorg" / "lint-hooks"
        hooks_dir = pkg_dir / "hooks"
        scripts_dir = hooks_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)

        hook_data = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": {"tool_name": "write_to_file"},
                        "hooks": [
                            {"type": "command", "command": "./scripts/lint.sh", "timeout": 10}
                        ],
                    }
                ]
            }
        }
        (hooks_dir / "hooks.json").write_text(json.dumps(hook_data))
        (scripts_dir / "lint.sh").write_text("#!/bin/bash\necho lint")

        pkg_info = _make_package_info(pkg_dir, "lint-hooks")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 1

        # Verify rewritten command in settings.json
        settings = json.loads((temp_project / ".claude" / "settings.json").read_text())
        cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert ".claude/hooks/lint-hooks/scripts/lint.sh" in cmd.replace("\\", "/")
        assert "./" not in cmd.replace("\\", "/")

        # Verify script was copied to Claude target location
        copied_script = temp_project / ".claude" / "hooks" / "lint-hooks" / "scripts" / "lint.sh"
        assert copied_script.exists()
        assert copied_script.read_text() == "#!/bin/bash\necho lint"

    def test_identical_user_hook_not_claimed_by_apm(self, temp_project):
        """Regression: User-owned hook identical to APM hook must survive reinstall.

        When a user manually adds a hook identical to one from an APM package,
        reinstalling the package should NOT delete the user hook. Both versions
        should coexist: the user hook (no _apm_source) and the APM hook (_apm_source
        in sidecar).
        """
        # Create user-owned Stop hook in settings.json
        user_hook = {
            "hooks": [
                {
                    "type": "command",
                    "command": "echo 'user stop hook'",
                    "timeout": 5,
                }
            ]
        }
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.write_text(json.dumps({"hooks": {"Stop": [user_hook]}}))

        # Create APM package with identical Stop hook
        pkg_dir = temp_project / "apm_modules" / "test-org" / "stop-hook-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        apm_hook_data = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "echo 'user stop hook'",
                                "timeout": 5,
                            }
                        ]
                    }
                ]
            }
        }
        (hooks_dir / "hooks.json").write_text(json.dumps(apm_hook_data))

        # Integrate the APM package
        pkg_info = _make_package_info(pkg_dir, "stop-hook-pkg")
        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        assert result.files_integrated == 1

        # Verify settings.json has both user hook and APM hook (no _apm_source in settings.json)
        settings = json.loads(settings_path.read_text())
        assert "Stop" in settings["hooks"]
        stop_hooks = settings["hooks"]["Stop"]
        assert len(stop_hooks) == 2  # Both user and APM hooks

        # Verify neither hook has _apm_source in settings.json (schema_strict strips it)
        assert all("_apm_source" not in h for h in stop_hooks)

        # Verify sidecar has the APM hook ownership info
        sidecar = json.loads((temp_project / ".claude" / "apm-hooks.json").read_text())
        assert "Stop" in sidecar
        assert len(sidecar["Stop"]) == 1
        assert sidecar["Stop"][0]["_apm_source"] == "stop-hook-pkg"

        # Now call sync_integration to simulate uninstall
        integrator.sync_integration(None, temp_project)

        # Verify user hook survives and APM hook is removed
        settings = json.loads(settings_path.read_text())
        assert "Stop" in settings["hooks"]
        stop_hooks = settings["hooks"]["Stop"]
        assert len(stop_hooks) == 1  # Only user hook remains
        assert "_apm_source" not in stop_hooks[0]

        # Verify sidecar is cleaned (no Stop hooks left in sidecar)
        if (temp_project / ".claude" / "apm-hooks.json").exists():
            sidecar = json.loads((temp_project / ".claude" / "apm-hooks.json").read_text())
            assert "Stop" not in sidecar or sidecar.get("Stop") == []

    def test_stale_sidecar_removed_on_sync(self, temp_project):
        """Regression: Stale sidecar is cleaned when settings.json has no hooks.

        When all APM hooks are removed from settings.json via sync_integration,
        and no other hooks remain, the sidecar file should be deleted.
        This prevents leftover sidecar files that are no longer referenced.
        """
        # Create settings.json with a single APM-owned hook (without _apm_source)
        apm_matcher = {
            "hooks": [
                {
                    "type": "command",
                    "command": "echo 'apm hook'",
                    "timeout": 5,
                }
            ]
        }
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.write_text(json.dumps({"hooks": {"Stop": [apm_matcher]}}))

        # Create sidecar file with matching ownership info (_apm_source included)
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        sidecar_matcher = {
            "hooks": [
                {
                    "type": "command",
                    "command": "echo 'apm hook'",
                    "timeout": 5,
                }
            ],
            "_apm_source": "test-pkg",
        }
        sidecar_path.write_text(json.dumps({"Stop": [sidecar_matcher]}))

        # Verify sidecar exists
        assert sidecar_path.exists()

        # Call sync_integration to remove APM entries
        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project)

        # Verify APM hook was removed from settings.json
        if settings_path.exists():
            settings = json.loads(settings_path.read_text())
            assert "hooks" not in settings or not settings["hooks"]

        # Verify stale sidecar was removed
        assert not sidecar_path.exists(), "Sidecar should be deleted when no hooks remain"


# ─── Sidecar robustness tests ────────────────────────────────────────────────


class TestSidecarRobustness:
    """Tests for sidecar file robustness: corrupt data, isinstance guards, and reinject."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".claude").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_corrupt_sidecar_degrades_gracefully_on_install(self, temp_project):
        """Corrupt sidecar JSON must not crash integrate_package_hooks_claude.

        When .claude/apm-hooks.json contains invalid JSON, the integrator
        must degrade gracefully: skip the sidecar, treat ownership metadata
        as empty, and complete the install successfully without raising.
        """
        # Write a valid settings.json with an existing hook
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.write_text(json.dumps({"hooks": {"Stop": []}}))

        # Write invalid JSON to the sidecar
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        sidecar_path.write_text("{this is: not valid json!!!")

        # Create a minimal APM package with a Stop hook
        pkg_dir = temp_project / "apm_modules" / "test-org" / "my-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        hook_data = {
            "hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": "echo stop", "timeout": 5}]}]
            }
        }
        (hooks_dir / "hooks.json").write_text(json.dumps(hook_data))

        pkg_info = _make_package_info(pkg_dir, "my-pkg")
        integrator = HookIntegrator()

        # Must not raise
        result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        assert result.files_integrated == 1

        # settings.json must have the new hook (install succeeded)
        settings = json.loads(settings_path.read_text())
        assert "Stop" in settings["hooks"]

    def test_corrupt_sidecar_degrades_gracefully_on_sync(self, temp_project):
        """Corrupt sidecar JSON must not crash sync_integration (uninstall path).

        When .claude/apm-hooks.json contains a JSON array instead of a dict,
        the sync path must treat ownership metadata as empty and not crash.
        """
        # Write settings.json with an APM-owned hook (no _apm_source in settings)
        apm_matcher = {"hooks": [{"type": "command", "command": "echo apm", "timeout": 5}]}
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.write_text(json.dumps({"hooks": {"Stop": [apm_matcher]}}))

        # Write non-dict JSON (array) to the sidecar
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        sidecar_path.write_text(json.dumps([{"_apm_source": "my-pkg"}]))

        # Must not raise
        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project)

        # settings.json should still be readable (no crash)
        assert settings_path.exists()

    def test_reinject_apm_source_happy_path(self):
        """_reinject_apm_source_from_sidecar correctly merges ownership into hooks.

        When the sidecar has valid data with _apm_source markers, and the
        settings.json hooks contain matching entries (same content, no _apm_source),
        the function must inject _apm_source back into the matching hook entries.
        """
        # Simulate what's on disk in settings.json hooks (no _apm_source)
        hooks = {
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop", "timeout": 5}]}],
            "PreToolUse": [
                {"hooks": [{"type": "command", "command": "echo pretool", "timeout": 10}]}
            ],
        }

        # Simulate the sidecar data (includes _apm_source)
        sidecar_data = {
            "Stop": [
                {
                    "hooks": [{"type": "command", "command": "echo stop", "timeout": 5}],
                    "_apm_source": "my-pkg",
                }
            ]
        }

        _reinject_apm_source_from_sidecar(hooks, sidecar_data)

        # The Stop hook must have _apm_source injected
        assert hooks["Stop"][0]["_apm_source"] == "my-pkg"

        # The PreToolUse hook has no matching sidecar entry — must remain untouched
        assert "_apm_source" not in hooks["PreToolUse"][0]

    def test_reinject_does_not_claim_user_hook_when_content_identical(self):
        """_reinject_apm_source_from_sidecar claims each sidecar entry at most once.

        When a user hook has identical content to an APM hook, only the first
        matching live entry gets claimed; the second stays user-owned.
        """
        # Two identical hooks on disk
        entry_a = {"hooks": [{"type": "command", "command": "echo hi", "timeout": 5}]}
        entry_b = {"hooks": [{"type": "command", "command": "echo hi", "timeout": 5}]}
        hooks = {"Stop": [entry_a, entry_b]}

        # Sidecar claims exactly one
        sidecar_data = {
            "Stop": [
                {
                    "hooks": [{"type": "command", "command": "echo hi", "timeout": 5}],
                    "_apm_source": "my-pkg",
                }
            ]
        }

        _reinject_apm_source_from_sidecar(hooks, sidecar_data)

        claimed = [e for e in hooks["Stop"] if "_apm_source" in e]
        unclaimed = [e for e in hooks["Stop"] if "_apm_source" not in e]
        assert len(claimed) == 1, "exactly one entry should be claimed by APM"
        assert len(unclaimed) == 1, "the other entry must remain user-owned"
        assert claimed[0]["_apm_source"] == "my-pkg"

    def test_reinject_empty_sidecar_is_noop(self):
        """_reinject_apm_source_from_sidecar with empty sidecar leaves hooks unchanged."""
        hooks = {"Stop": [{"hooks": [{"type": "command", "command": "echo stop", "timeout": 5}]}]}
        original_stop = [dict(e) for e in hooks["Stop"]]

        _reinject_apm_source_from_sidecar(hooks, {})

        assert hooks["Stop"] == original_stop


# ─── Cursor integration tests ────────────────────────────────────────────────


class TestCursorIntegration:
    """Tests for Cursor hook integration (.cursor/hooks.json merge)."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".cursor").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def _setup_hookify_package(self, project: Path) -> PackageInfo:
        """Create a hookify-like package structure."""
        pkg_dir = project / "apm_modules" / "anthropics" / "hookify"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hooks.json").write_text(json.dumps(HOOKIFY_HOOKS_JSON, indent=2))

        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            (hooks_dir / script).write_text(f"#!/usr/bin/env python3\n# {script}")

        return _make_package_info(pkg_dir, "hookify")

    def test_integrate_hookify_cursor(self, temp_project):
        """Test Cursor integration of hookify plugin (merge into hooks.json)."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_cursor(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 4

        # Check hooks.json was created/updated
        hooks_path = temp_project / ".cursor" / "hooks.json"
        assert hooks_path.exists()

        config = json.loads(hooks_path.read_text())
        assert "hooks" in config
        assert config["version"] == 1
        assert "preToolUse" in config["hooks"]
        assert "postToolUse" in config["hooks"]
        assert "stop" in config["hooks"]
        assert "beforeSubmitPrompt" in config["hooks"]

        # Ownership stays in the external APM sidecar, not the native schema.
        assert "_apm_source" not in config["hooks"]["preToolUse"][0]
        sidecar = json.loads((temp_project / ".cursor" / "apm-hooks.json").read_text())
        assert sidecar["preToolUse"][0]["_apm_source"] == "hookify"

        # Verify rewritten paths point to .cursor/hooks/ (normalize separators)
        cmd = config["hooks"]["preToolUse"][0]["command"]
        assert ".cursor/hooks/hookify/hooks/pretooluse.py" in cmd.replace("\\", "/")

    def test_skips_when_no_cursor_dir(self, temp_project):
        """Test that Cursor integration is skipped when .cursor/ doesn't exist."""
        # Remove .cursor/ directory
        shutil.rmtree(temp_project / ".cursor")

        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_cursor(pkg_info, temp_project)

        assert result.files_integrated == 0
        assert result.scripts_copied == 0
        assert not (temp_project / ".cursor" / "hooks.json").exists()

    def test_merge_into_existing_hooks_json(self, temp_project):
        """Test that hooks are merged into existing hooks.json without clobbering."""
        hooks_path = temp_project / ".cursor" / "hooks.json"
        hooks_path.write_text(
            json.dumps({"hooks": {"afterFileEdit": [{"command": "echo user-hook"}]}})
        )

        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")

        pkg_info = _make_package_info(pkg_dir, "ralph-loop")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_cursor(pkg_info, temp_project)  # noqa: F841

        config = json.loads(hooks_path.read_text())
        # User hook preserved
        assert len(config["hooks"]["afterFileEdit"]) == 1
        assert config["hooks"]["afterFileEdit"][0]["command"] == "echo user-hook"
        # New hook added
        assert "stop" in config["hooks"]
        assert "_apm_source" not in config["hooks"]["stop"][0]
        sidecar = json.loads((temp_project / ".cursor" / "apm-hooks.json").read_text())
        assert sidecar["stop"][0]["_apm_source"] == "pkg"

    def test_additive_merge_same_event(self, temp_project):
        """Test that multiple packages can add hooks to the same event."""
        integrator = HookIntegrator()

        # First package
        pkg1_dir = temp_project / "apm_modules" / "ralph-loop"
        hooks1_dir = pkg1_dir / "hooks"
        hooks1_dir.mkdir(parents=True, exist_ok=True)
        (hooks1_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks1_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")
        pkg1_info = _make_package_info(pkg1_dir, "ralph-loop")

        integrator.integrate_package_hooks_cursor(pkg1_info, temp_project)

        # Second package with same event
        pkg2_dir = temp_project / "apm_modules" / "other-pkg"
        hooks2_dir = pkg2_dir / "hooks"
        hooks2_dir.mkdir(parents=True, exist_ok=True)
        (hooks2_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [{"hooks": [{"type": "command", "command": "echo other-stop"}]}]
                    }
                }
            )
        )
        pkg2_info = _make_package_info(pkg2_dir, "other-pkg")

        integrator.integrate_package_hooks_cursor(pkg2_info, temp_project)

        config = json.loads((temp_project / ".cursor" / "hooks.json").read_text())
        # Both entries present under native stop.
        assert len(config["hooks"]["stop"]) == 2
        assert all("_apm_source" not in entry for entry in config["hooks"]["stop"])
        sidecar = json.loads((temp_project / ".cursor" / "apm-hooks.json").read_text())
        # One canonical order by source, whatever the addition order (#5285).
        assert [entry["_apm_source"] for entry in sidecar["stop"]] == [
            "other-pkg",
            "ralph-loop",
        ]

    def test_scripts_copied_to_cursor_hooks_dir(self, temp_project):
        """Test that scripts are copied to .cursor/hooks/<pkg>/."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks_cursor(pkg_info, temp_project)  # noqa: F841

        # Verify scripts exist under .cursor/hooks/hookify/
        scripts_dir = temp_project / ".cursor" / "hooks" / "hookify" / "hooks"
        assert scripts_dir.exists()
        assert (scripts_dir / "pretooluse.py").exists()
        assert (scripts_dir / "posttooluse.py").exists()
        assert (scripts_dir / "stop.py").exists()
        assert (scripts_dir / "userpromptsubmit.py").exists()

    def test_sync_removes_cursor_hook_entries(self, temp_project):
        """Test that sync removes APM-managed entries from .cursor/hooks.json."""
        hooks_path = temp_project / ".cursor" / "hooks.json"
        hooks_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "_apm_source": "ralph-loop",
                                "hooks": [{"type": "command", "command": "..."}],
                            },
                            {"command": "echo user-hook"},
                        ],
                        "PreToolUse": [
                            {
                                "_apm_source": "hookify",
                                "hooks": [{"type": "command", "command": "..."}],
                            }
                        ],
                    }
                }
            )
        )

        integrator = HookIntegrator()
        stats = integrator.sync_integration(None, temp_project)  # noqa: F841

        updated = json.loads(hooks_path.read_text())
        # APM entries removed, user entries preserved
        assert "Stop" in updated["hooks"]
        assert len(updated["hooks"]["Stop"]) == 1
        assert "_apm_source" not in updated["hooks"]["Stop"][0]
        # PreToolUse completely removed (only had APM entries)
        assert "PreToolUse" not in updated["hooks"]

    def test_sync_removes_cursor_hooks_scripts(self, temp_project):
        """Test that sync removes .cursor/hooks/ scripts via manifest mode."""
        cursor_hooks = temp_project / ".cursor" / "hooks" / "hookify"
        cursor_hooks.mkdir(parents=True, exist_ok=True)
        (cursor_hooks / "pretooluse.py").write_text("# script")

        integrator = HookIntegrator()
        managed_files = {".cursor/hooks/hookify/pretooluse.py"}
        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=managed_files,
            managed_file_hashes=compute_deployed_hashes(managed_files, temp_project),
            evidence=receipted_evidence(temp_project),
        )

        assert stats["files_removed"] == 1
        assert not (temp_project / ".cursor" / "hooks").exists()

    def test_sync_removes_empty_hooks_key_cursor(self, temp_project, tmp_path, monkeypatch):
        """A hooks.json APM created, left with only Cursor's version skeleton, is deleted (#4852)."""
        from apm_cli.integration.config_file_provenance import recorded_config_write

        monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
        hooks_path = temp_project / ".cursor" / "hooks.json"
        with recorded_config_write(hooks_path, manifest_root=temp_project):
            hooks_path.write_text(
                json.dumps(
                    {"version": 1, "hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}}
                )
            )

        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project)

        assert not hooks_path.exists()

    def test_sync_keeps_cursor_hooks_with_a_non_default_version_type(self, temp_project):
        """``version: true`` is not Cursor's injected ``version: 1``: the file stays."""
        hooks_path = temp_project / ".cursor" / "hooks.json"
        hooks_path.write_text(
            json.dumps({"version": True, "hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}})
        )

        HookIntegrator().sync_integration(None, temp_project)

        assert json.loads(hooks_path.read_text()) == {"version": True}

    def test_cursor_version_emitted_on_fresh_install(self, temp_project):
        """Fresh .cursor/hooks.json must contain top-level "version": 1."""
        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        integrator.integrate_package_hooks_cursor(pkg_info, temp_project)

        hooks_path = temp_project / ".cursor" / "hooks.json"
        assert hooks_path.exists()
        config = json.loads(hooks_path.read_text())
        assert config.get("version") == 1

    def test_cursor_existing_version_preserved(self, temp_project):
        """Unsupported existing versions are rejected, not overwritten."""
        hooks_path = temp_project / ".cursor" / "hooks.json"
        hooks_path.write_text(json.dumps({"version": 2, "hooks": {}}))

        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        with pytest.raises(HookContractError, match="requires version 1"):
            integrator.integrate_package_hooks_cursor(pkg_info, temp_project)

        config = json.loads(hooks_path.read_text())
        assert config.get("version") == 2

    def test_cursor_existing_unknown_top_level_key_rejected(self, temp_project):
        """Unsupported top-level keys Cursor would not load are rejected, not silently kept."""
        hooks_path = temp_project / ".cursor" / "hooks.json"
        hooks_path.write_text(json.dumps({"version": 1, "hooks": {}, "unsupportedKey": True}))

        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()

        with pytest.raises(HookContractError, match="unsupported top-level keys"):
            integrator.integrate_package_hooks_cursor(pkg_info, temp_project)

        config = json.loads(hooks_path.read_text())
        assert config.get("unsupportedKey") is True

    def test_fallback_preflight_forwards_retiring_targets(self, temp_project):
        """``_integrate_merged_hooks`` always re-checks Cursor/import sources
        at its own write boundary, unconditionally, even when an up-front
        ``preflight_hooks_for_targets`` call already ran for this plan
        (#3129). That check must still honor ``retiring_targets`` or a
        target slated for safe retirement this run can be misflagged as an
        import-coexistence conflict. Verified at the exact plumbing
        boundary (the forwarded kwarg), not by re-deriving the full
        overlap-detection algorithm.
        """
        from apm_cli.install.deployable_source_plan import DeployableSourcePlan
        from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()
        # Only _integrate_merged_hooks runs here, so its unconditional check
        # is the ONLY preflight for this single invocation.
        selection = integrator.select_hook_sources_for_target(pkg_info, "cursor")
        source_plan = DeployableSourcePlan(
            source_root=temp_project, paths=frozenset(), hook_source_selection=selection
        )
        expected_retiring = frozenset({"claude"})

        with patch("apm_cli.integration.hook_integrator.preflight_cursor_hooks") as mock_preflight:
            integrator._integrate_merged_hooks(
                _MERGE_HOOK_TARGETS["cursor"],
                pkg_info,
                temp_project,
                source_plan=source_plan,
                retiring_targets=expected_retiring,
            )

        mock_preflight.assert_called_once()
        assert mock_preflight.call_args.kwargs["retiring_targets"] == expected_retiring

    def test_integrate_merged_hooks_rechecks_preflight_after_upfront_run(self, temp_project):
        """Mutation-break proof for the #3129 cached-plan bypass.

        The up-front ``preflight_hooks_for_targets`` call and the per-target
        write boundary inside ``_integrate_merged_hooks`` must each call
        ``preflight_cursor_hooks`` independently. If a "run once per plan"
        cache bit is reintroduced (the removed ``cursor_preflight_done``
        field), the per-target call below would be skipped and the mock's
        total call count would stay at 1 instead of reaching 2.
        """
        from apm_cli.install.deployable_source_plan import DeployableSourcePlan
        from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_info = self._setup_hookify_package(temp_project)
        integrator = HookIntegrator()
        source_plan = DeployableSourcePlan.create(
            pkg_info,
            [KNOWN_TARGETS["cursor"]],
            skill_subset=None,
            hooks_approved=True,
            canvas_approved=False,
            skip_bin=True,
        )
        assert source_plan.hook_source_selection is not None

        with patch("apm_cli.integration.hook_integrator.preflight_cursor_hooks") as mock_preflight:
            integrator.preflight_hooks_for_targets(pkg_info, temp_project, source_plan)
            assert mock_preflight.call_count == 1

            integrator._integrate_merged_hooks(
                _MERGE_HOOK_TARGETS["cursor"],
                pkg_info,
                temp_project,
                source_plan=source_plan,
            )
            assert mock_preflight.call_count == 2


# ─── Sync/cleanup tests ──────────────────────────────────────────────────────


class TestSyncIntegration:
    """Tests for sync_integration (nuke-and-regenerate during uninstall)."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_sync_removes_vscode_hook_files(self, temp_project):
        """Test that sync removes all *-apm.json files from .github/hooks/."""
        hooks_dir = temp_project / ".github" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        (hooks_dir / "hookify-hooks-apm.json").write_text("{}")
        (hooks_dir / "ralph-loop-hooks-apm.json").write_text("{}")
        (hooks_dir / "user-custom.json").write_text("{}")  # Should NOT be removed

        integrator = HookIntegrator()
        stats = integrator.sync_integration(None, temp_project)

        assert stats["files_removed"] == 2
        assert not (hooks_dir / "hookify-hooks-apm.json").exists()
        assert not (hooks_dir / "ralph-loop-hooks-apm.json").exists()
        assert (hooks_dir / "user-custom.json").exists()

    def test_sync_removes_scripts_directory(self, temp_project):
        """Test that sync removes scripts via manifest mode and cleans empty parents."""
        hooks_dir = temp_project / ".github" / "hooks"
        scripts_dir = hooks_dir / "scripts" / "hookify" / "hooks"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "pretooluse.py").write_text("# script")

        integrator = HookIntegrator()
        managed_files = {".github/hooks/scripts/hookify/hooks/pretooluse.py"}
        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=managed_files,
            managed_file_hashes=compute_deployed_hashes(managed_files, temp_project),
            evidence=receipted_evidence(temp_project),
        )

        assert stats["files_removed"] == 1
        assert not (hooks_dir / "scripts").exists()

    def test_sync_removes_claude_hook_entries(self, temp_project):
        """Test that sync removes APM-managed entries from .claude/settings.json."""
        claude_dir = temp_project / ".claude"
        claude_dir.mkdir()
        settings_path = claude_dir / "settings.json"

        settings = {
            "model": "claude-sonnet-4-20250514",
            "hooks": {
                "Stop": [
                    {"_apm_source": "ralph-loop", "hooks": [{"type": "command", "command": "..."}]},
                    {"hooks": [{"type": "command", "command": "echo user-hook"}]},
                ],
                "PreToolUse": [
                    {"_apm_source": "hookify", "hooks": [{"type": "command", "command": "..."}]}
                ],
            },
        }
        settings_path.write_text(json.dumps(settings))

        integrator = HookIntegrator()
        stats = integrator.sync_integration(None, temp_project)  # noqa: F841

        updated_settings = json.loads(settings_path.read_text())
        # Model preserved
        assert updated_settings["model"] == "claude-sonnet-4-20250514"
        # APM entries removed, user entries preserved
        assert "Stop" in updated_settings["hooks"]
        assert len(updated_settings["hooks"]["Stop"]) == 1
        assert "_apm_source" not in updated_settings["hooks"]["Stop"][0]
        # PreToolUse completely removed (only had APM entries)
        assert "PreToolUse" not in updated_settings["hooks"]

    def test_sync_removes_claude_hooks_dir(self, temp_project):
        """Test that sync removes .claude/hooks/ scripts via manifest mode and cleans empty parents."""
        claude_hooks = temp_project / ".claude" / "hooks" / "hookify"
        claude_hooks.mkdir(parents=True, exist_ok=True)
        (claude_hooks / "pretooluse.py").write_text("# script")

        integrator = HookIntegrator()
        managed_files = {".claude/hooks/hookify/pretooluse.py"}
        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=managed_files,
            managed_file_hashes=compute_deployed_hashes(managed_files, temp_project),
            evidence=receipted_evidence(temp_project),
        )

        assert stats["files_removed"] == 1
        assert not (temp_project / ".claude" / "hooks").exists()

    def test_sync_empty_project(self, temp_project):
        """Test sync on project with no hook artifacts."""
        integrator = HookIntegrator()
        stats = integrator.sync_integration(None, temp_project)
        assert stats["files_removed"] == 0
        assert stats["errors"] == 0

    def test_sync_removes_empty_hooks_key(self, temp_project, tmp_path, monkeypatch):
        """Empty hooks key goes; a settings.json APM created and left empty is deleted (#4852)."""
        from apm_cli.integration.config_file_provenance import recorded_config_write

        monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
        claude_dir = temp_project / ".claude"
        claude_dir.mkdir()
        settings_path = claude_dir / "settings.json"
        settings = {"hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}}
        with recorded_config_write(settings_path, manifest_root=temp_project):
            settings_path.write_text(json.dumps(settings))

        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project)

        assert not settings_path.exists()

    def test_user_scope_cleanup_skips_a_link_to_a_fifo(self, tmp_path):
        """A user-scope config linked to a FIFO is counted and kept, never opened blocking (#5541)."""
        if not hasattr(os, "mkfifo"):
            pytest.skip("needs a FIFO")
        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)
        link = tmp_path / "settings.json"
        link.symlink_to(fifo)
        stats = {"files_removed": 0, "errors": 0}

        HookIntegrator._clean_apm_entries_from_json(link, stats, root=None)

        assert stats["errors"] == 1
        assert link.is_symlink() and os.readlink(link) == str(fifo)

    def test_user_scope_cleanup_never_deletes_a_link_target(self, tmp_path, monkeypatch):
        """Emptying a -g config reached through a dotfiles link keeps its target and link (#5541)."""
        from apm_cli.integration import config_file_provenance as provenance

        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.delenv("APM_HOME", raising=False)
        target = home / "dotfiles" / "settings.json"
        target.parent.mkdir(parents=True)
        with provenance.recorded_config_write(target, skeleton={}):  # APM created it
            target.write_text(json.dumps({"hooks": {"Stop": [{"_apm_source": "pkg"}]}}))
        link = home / ".claude" / "settings.json"
        link.parent.mkdir()
        link.symlink_to(target)
        stats = {"files_removed": 0, "errors": 0}

        HookIntegrator._clean_apm_source_from_json(
            link,
            frozenset({"pkg"}),
            stats,
            container="hooks",
            sidecar_path=link.parent / "apm-hooks.json",
            defaults={},
            root=home,
            user_scope=True,
        )

        assert link.is_symlink() and os.path.samefile(os.readlink(link), target)
        assert target.is_file() and "_apm_source" not in target.read_text()

    def test_cleanup_never_deletes_below_a_symlinked_ancestor(self, tmp_path):
        """A hook file under a symlinked ancestor below the root is kept, never written (#5541)."""
        outside = tmp_path / "outside"
        (outside / "windsurf").mkdir(parents=True)
        hooks_path = outside / "windsurf" / "hooks.json"
        hooks_path.write_text(
            json.dumps({"hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}})
        )
        root = tmp_path / "home"
        root.mkdir()
        (root / ".codeium").symlink_to(outside, target_is_directory=True)
        stats = {"files_removed": 0, "errors": 0}

        before = hooks_path.read_bytes()

        HookIntegrator._clean_apm_entries_from_json(
            root / ".codeium" / "windsurf" / "hooks.json", stats, root=root
        )

        assert hooks_path.read_bytes() == before
        assert stats["errors"] == 1

    def test_sync_never_deletes_through_a_symlinked_target_dir(self, temp_project, tmp_path):
        """A settings.json behind a symlinked .claude is kept, never written (#5541)."""
        outside = tmp_path / "outside-claude"
        outside.mkdir()
        settings_path = outside / "settings.json"
        settings_path.write_text(
            json.dumps({"hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}})
        )
        (temp_project / ".claude").symlink_to(outside, target_is_directory=True)
        before = settings_path.read_bytes()

        stats = HookIntegrator().sync_integration(None, temp_project)

        assert settings_path.read_bytes() == before
        assert stats["errors"] >= 1

    @pytest.mark.parametrize(
        "user_keys",
        [{"permissions": {"allow": ["Bash(ls)"]}}, {"version": 1}],
        ids=["permissions", "cursor-default-is-claude-user-key"],
    )
    def test_sync_keeps_settings_with_user_keys(self, temp_project, user_keys):
        """A settings.json that also holds the user's keys stays, without APM's hooks.

        Cursor's injected ``version: 1`` is a user key in Claude's settings.
        """
        claude_dir = temp_project / ".claude"
        claude_dir.mkdir()
        settings_path = claude_dir / "settings.json"
        settings = {**user_keys, "hooks": {"Stop": [{"_apm_source": "test", "hooks": []}]}}
        settings_path.write_text(json.dumps(settings))

        HookIntegrator().sync_integration(None, temp_project)

        assert json.loads(settings_path.read_text()) == user_keys


# ─── Script path rewriting tests ─────────────────────────────────────────────


class TestScriptPathRewriting:
    """Tests for command path rewriting logic."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_rewrite_claude_plugin_root(self, temp_project):
        """Test rewriting ${CLAUDE_PLUGIN_ROOT} variable."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "script.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/script.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert ".github/hooks/scripts/my-pkg/hooks/script.sh" in cmd
        assert len(scripts) == 1

    def test_system_command_unchanged(self, temp_project):
        """Test that system commands are not modified."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "npx prettier --check .",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert cmd == "npx prettier --check ."
        assert len(scripts) == 0

    def test_rewrite_for_claude_target(self, temp_project):
        """Test that Claude target uses .claude/hooks/ path."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "run.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh",
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert ".claude/hooks/my-pkg/hooks/run.sh" in cmd
        assert len(scripts) == 1

    def test_rewrite_plugin_root_with_quote_before_separator(self, temp_project):
        """A quote between the variable and the separator must not defeat the matcher."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "probe.py").write_text("print('ok')", encoding="utf-8")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/probe.py',
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert ".github/hooks/scripts/my-pkg/hooks/probe.py" in cmd
        assert len(scripts) == 1
        assert cmd.count('"') % 2 == 0

    def test_rewrite_plugin_root_with_single_quote_before_separator(self, temp_project):
        """Single quotes normalize to an expandable, balanced command."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "probe.py").write_text("print('ok')", encoding="utf-8")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "python3 '${CLAUDE_PLUGIN_ROOT}'/hooks/probe.py",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert ".github/hooks/scripts/my-pkg/hooks/probe.py" in cmd
        assert len(scripts) == 1
        assert "'" not in cmd
        assert cmd.count('"') == 2

    def test_quote_before_separator_matches_fully_quoted_spelling(self, temp_project):
        """Both spellings must produce the same rewritten command."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "run.sh").write_text("#!/bin/bash", encoding="utf-8")

        integrator = HookIntegrator()
        split_quote, split_scripts = integrator._rewrite_command_for_target(
            'bash "${CLAUDE_PLUGIN_ROOT}"/hooks/run.sh',
            pkg_dir,
            "my-pkg",
            "claude",
        )
        wrapped_quote, wrapped_scripts = integrator._rewrite_command_for_target(
            'bash "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh"',
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert split_quote == wrapped_quote
        assert len(split_scripts) == len(wrapped_scripts) == 1

    @pytest.mark.parametrize("operator", ("&&", ";", "|"))
    def test_quote_before_separator_stops_before_shell_operator(self, temp_project, operator):
        """Adjacent shell operators must remain outside the rewritten path."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "probe.py").write_text("print('ok')", encoding="utf-8")

        cmd, scripts = HookIntegrator()._rewrite_command_for_target(
            f'python3 "${{CLAUDE_PLUGIN_ROOT}}"/hooks/probe.py{operator}echo done',
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert f"{operator}echo done" in cmd
        assert cmd.count('"') == 2
        assert len(scripts) == 1

    def test_quote_before_separator_preserves_escaped_space(self, temp_project):
        """An escaped space remains part of the balanced quoted script path."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "my script.py").write_text("print('ok')", encoding="utf-8")

        cmd, scripts = HookIntegrator()._rewrite_command_for_target(
            r'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/my\ script.py',
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert ".claude/hooks/my-pkg/hooks/my script.py" in cmd
        assert cmd.count('"') == 2
        assert len(scripts) == 1

    def test_quote_normalization_handles_long_escaped_input(self):
        """Long escaped input must normalize without pathological matching."""
        escaped_path = r"\ " * 5000

        normalized = normalize_quoted_plugin_root(
            f'python3 "${{CLAUDE_PLUGIN_ROOT}}"/hooks/{escaped_path}probe.py'
        )

        assert normalized.startswith('python3 "${CLAUDE_PLUGIN_ROOT}/hooks/')
        assert normalized.endswith('probe.py"')

    def test_missing_script_with_quote_before_separator_warns(self, temp_project, capsys):
        """An unresolvable plugin-root reference must not be silently dropped."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        _, scripts = integrator._rewrite_command_for_target(
            'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/absent.py',
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert len(scripts) == 0
        assert "Hook script not found" in capsys.readouterr().out

    def test_unparseable_plugin_root_reference_warns(self, temp_project, capsys):
        """A reference the matcher cannot parse must still produce a diagnostic."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            'echo "${CLAUDE_PLUGIN_ROOT}"',
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert len(scripts) == 0
        assert cmd == 'echo "${CLAUDE_PLUGIN_ROOT}"'
        output = capsys.readouterr().out
        assert "Plugin-root reference has no path" in output
        assert "Add a package-relative path after the token" in output

    def test_unparseable_plugin_root_warning_escapes_control_characters(self, temp_project, capsys):
        """A package-controlled residual cannot inject terminal controls."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        HookIntegrator()._rewrite_command_for_target(
            'echo "${CLAUDE_PLUGIN_ROOT}\x1b[31m"',
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        out = capsys.readouterr().out
        assert "\x1b[31m" not in out
        assert "${CLAUDE_PLUGIN_ROOT}?[31m" in out

    def test_missing_plugin_root_path_warning_escapes_control_characters(
        self, temp_project, capsys
    ):
        """A matched missing path cannot inject terminal controls."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        HookIntegrator()._rewrite_command_for_target(
            "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/missing\x1b[31m.py",
            pkg_dir,
            "unsafe-package",
            "vscode",
        )

        out = capsys.readouterr().out
        assert "\x1b[31m" not in out
        assert "unsafe-package" in out
        assert "missing?[31m.py" in "".join(out.split())

    def test_mismatched_quotes_around_plugin_root_warns(self, temp_project, capsys):
        """Mismatched quotes are not normalized, so the residual scan must report them."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "probe.py").write_text("print('ok')", encoding="utf-8")

        integrator = HookIntegrator()
        _, scripts = integrator._rewrite_command_for_target(
            "python3 \"${CLAUDE_PLUGIN_ROOT}'/hooks/probe.py",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert len(scripts) == 0
        output = capsys.readouterr().out
        assert "Unresolved plugin-root reference" in output
        assert "Ensure the quote marks match" in output

    def test_plugin_root_path_traversal_warns(self, temp_project, capsys):
        """A rejected traversal must remain visible to the package author."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        _, scripts = HookIntegrator()._rewrite_command_for_target(
            "python3 ${CLAUDE_PLUGIN_ROOT}/../outside.py",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert scripts == []
        output = capsys.readouterr().out
        assert "Hook path escapes package 'my-pkg'" in output
        assert "Keepthepathinsidethepackage" in "".join(output.split())
        assert "Hook script not found" not in output

    def test_resolved_plugin_root_emits_no_residual_warning(self, temp_project, capsys):
        """The residual scan must stay quiet when every reference was rewritten."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "probe.py").write_text("print('ok')", encoding="utf-8")

        integrator = HookIntegrator()
        for command in (
            "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/probe.py",
            'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/probe.py"',
            'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/probe.py',
        ):
            integrator._rewrite_command_for_target(command, pkg_dir, "my-pkg", "vscode")
            assert "Unresolved plugin-root reference" not in capsys.readouterr().out

    def test_missing_script_warns_once_not_twice(self, temp_project, capsys):
        """A matched-but-missing script must not also trip the residual scan."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        integrator._rewrite_command_for_target(
            "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/absent.py",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        out = capsys.readouterr().out
        assert "Hook script not found" in out
        assert "Unresolved plugin-root reference" not in out

    def test_rewrite_claude_project_powershell_path_is_cwd_independent(self, temp_project):
        """Claude project PowerShell hooks must use Claude's project-root variable."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "run.ps1").write_text("Write-Host 'ok'", encoding="utf-8")

        cmd, scripts = HookIntegrator()._rewrite_command_for_target(
            'pwsh -NoProfile -File "${CLAUDE_PLUGIN_ROOT}/scripts/run.ps1"',
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert cmd == (
            'pwsh -NoProfile -File "$env:CLAUDE_PROJECT_DIR/.claude/hooks/my-pkg/scripts/run.ps1"'
        )
        assert len(scripts) == 1

    def test_rewrite_claude_project_powershell_key_uses_env_syntax(self, temp_project):
        """Claude conversion must preserve a flat PowerShell handler's shell syntax."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "run.ps1").write_text("Write-Host 'ok'", encoding="utf-8")

        rewritten, scripts = HookIntegrator()._rewrite_hooks_data(
            {"hooks": {"Stop": [{"powershell": '& "./scripts/run.ps1"'}]}},
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert rewritten["hooks"]["Stop"][0]["powershell"] == (
            '& "$env:CLAUDE_PROJECT_DIR/.claude/hooks/my-pkg/scripts/run.ps1"'
        )
        assert len(scripts) == 1

    def test_rejects_claude_project_path_with_shell_expansion_characters(self):
        """Claude project paths must not permit shell expansion from filenames."""
        with pytest.raises(
            ValueError,
            match=r"Claude project hook paths cannot contain shell expansion characters",
        ):
            HookIntegrator._project_scoped_command_path(
                "sh ./run.sh",
                "claude",
                ".claude/hooks/my-pkg/scripts/$(id).sh",
                None,
            )

    def test_nonexistent_script_not_rewritten(self, temp_project):
        """Test that references to non-existent scripts are left as-is."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/missing/script.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        # Variable is left in the command since the file doesn't exist
        assert "${CLAUDE_PLUGIN_ROOT}" in cmd
        assert len(scripts) == 0

    def test_rewrite_preserves_binary_prefix(self, temp_project):
        """Test that binary prefix (e.g., python3) is preserved in rewritten commands."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "check.py").write_text("#!/usr/bin/env python3")

        integrator = HookIntegrator()
        cmd, _ = integrator._rewrite_command_for_target(
            "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/check.py",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert cmd.startswith("python3 ")
        assert cmd.endswith("hooks/check.py")

    def test_rewrite_relative_path_with_hook_file_dir(self, temp_project):
        """Test that ./path is resolved from hook_file_dir, not package root."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        scripts_dir = hooks_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "lint.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        # Script lives at hooks/scripts/lint.sh — only resolvable from hooks/ dir
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/lint.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
            hook_file_dir=hooks_dir,
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/lint.sh" in cmd
        assert len(scripts) == 1
        assert scripts[0][0] == (scripts_dir / "lint.sh").resolve()

    def test_rewrite_relative_path_fails_without_hook_file_dir(self, temp_project):
        """Test that ./path is NOT found when resolved from package root (no hook_file_dir)."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        scripts_dir = hooks_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "lint.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        # Without hook_file_dir, resolves from pkg_dir — scripts/lint.sh doesn't exist there
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/lint.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        # Script not found at pkg_dir/scripts/lint.sh, so left unchanged
        assert cmd == "./scripts/lint.sh"
        assert len(scripts) == 0

    def test_rewrite_rejects_plugin_root_path_traversal(self, temp_project):
        """Test that ${CLAUDE_PLUGIN_ROOT}/../ paths are rejected (path traversal)."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        # Create a file outside the package directory
        secret = temp_project / "secrets.txt"
        secret.write_text("top-secret")

        # R76 (regent 17:47): the escaping entry is refused, never deployed as raw text (#5565).
        kept = {"type": "command", "command": "true"}
        data = {
            "hooks": {
                "Stop": [{"hooks": [{"command": "cat ${CLAUDE_PLUGIN_ROOT}/../secrets.txt"}, kept]}]
            }
        }
        rewritten, scripts = HookIntegrator()._rewrite_hooks_data(
            data, pkg_dir, "evil-pkg", "vscode"
        )

        assert rewritten == {"hooks": {"Stop": [{"hooks": [kept]}]}}
        assert scripts == []

    def test_rewrite_rejects_relative_path_traversal(self, temp_project):
        """Test that ./../../ paths are rejected (path traversal via relative refs)."""
        pkg_dir = temp_project / "pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        # Create a file outside the package directory
        secret = temp_project / "secrets.txt"
        secret.write_text("top-secret")

        # R76 (regent 17:47): the escaping entry is refused, never deployed as raw text (#5565).
        data = {"hooks": {"Stop": [{"hooks": [{"command": "./../../secrets.txt"}]}]}}
        rewritten, scripts = HookIntegrator()._rewrite_hooks_data(
            data, pkg_dir, "evil-pkg", "claude", hook_file_dir=hooks_dir
        )

        assert rewritten == {"hooks": {}}
        assert scripts == []

    def test_rewrite_bash_key(self, temp_project):
        """Test rewriting the bash key (GitHub Copilot format)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "check.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/check.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/check.sh" in cmd
        assert len(scripts) == 1

    def test_rewrite_powershell_key(self, temp_project):
        """Test rewriting the powershell key (GitHub Copilot format)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "check.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/check.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/check.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_windows_key(self, temp_project):
        """Test rewriting the windows key (GitHub Copilot format)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "scan-secrets.ps1").write_text("Write-Host 'scanning'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/scan-secrets.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/scan-secrets.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_linux_key(self, temp_project):
        """Test rewriting the linux key (VS Code OS-specific override)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/validate.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in cmd
        assert len(scripts) == 1

    def test_rewrite_osx_key(self, temp_project):
        """Test rewriting the osx key (VS Code OS-specific override)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "format-mac.sh").write_text("#!/bin/bash")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/format-mac.sh",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "./" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/format-mac.sh" in cmd
        assert len(scripts) == 1

    # -- Windows backslash path tests ------------------------------------------

    def test_rewrite_backslash_relative_path(self, temp_project):
        """Test rewriting .\\ backslash relative path (Windows convention)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "scan.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            ".\\scripts\\scan.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert ".\\" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/scan.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_backslash_with_command_prefix(self, temp_project):
        """Test .\\ path preceded by command text (e.g. pwsh -File .\\scan.ps1)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "scan.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "pwsh -File .\\scripts\\scan.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert cmd.startswith("pwsh -File ")
        assert ".\\" not in cmd
        assert ".github/hooks/scripts/my-pkg/scripts/scan.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_backslash_plugin_root(self, temp_project):
        """Test ${CLAUDE_PLUGIN_ROOT} with backslash separators."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "validate.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "pwsh ${CLAUDE_PLUGIN_ROOT}\\hooks\\validate.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        assert "\\" not in cmd
        assert cmd.startswith("pwsh ")
        assert ".github/hooks/scripts/my-pkg/hooks/validate.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_backslash_normalizes_to_forward_slash(self, temp_project):
        """Output paths always use forward slashes regardless of input."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "sub" / "dir").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "sub" / "dir" / "run.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            ".\\sub\\dir\\run.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert "\\" not in cmd
        assert ".github/hooks/scripts/my-pkg/sub/dir/run.ps1" in cmd
        # Target path in scripts_to_copy also uses forward slashes
        assert all("\\" not in target_rel for _, target_rel in scripts)

    def test_rewrite_backslash_path_traversal_rejected(self, temp_project):
        """Backslash path traversal (..\\) is still rejected."""
        pkg_dir = temp_project / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        # Create file outside package dir
        (temp_project / "secret.ps1").write_text("bad")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(  # noqa: RUF059
            ".\\..\\secret.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        # Path traversal should be rejected — command unchanged, no scripts
        assert len(scripts) == 0

    def test_rewrite_hooks_data_windows_backslash_flat(self, temp_project):
        """Test _rewrite_hooks_data handles backslash paths in windows key."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        data = {
            "hooks": {
                "preToolUse": [
                    {
                        "type": "command",
                        "bash": "./scripts/validate.sh",
                        "windows": ".\\scripts\\validate.ps1",
                    }
                ]
            }
        }
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["preToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["bash"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.ps1" in hook["windows"]
        assert "\\" not in hook["windows"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_windows_flat_format(self, temp_project):
        """Test _rewrite_hooks_data handles windows key in flat format (GitHub Copilot)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate.ps1").write_text("Write-Host 'ok'")

        data = {
            "version": 1,
            "hooks": {
                "preToolUse": [
                    {
                        "type": "command",
                        "bash": "./scripts/validate.sh",
                        "windows": "./scripts/validate.ps1",
                    }
                ]
            },
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["preToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["bash"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.ps1" in hook["windows"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_windows_nested_format(self, temp_project):
        """Test _rewrite_hooks_data handles windows key in nested format (Claude-style)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate.ps1").write_text("Write-Host 'ok'")

        data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "./scripts/validate.sh",
                                "windows": "./scripts/validate.ps1",
                            }
                        ],
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PreToolUse"][0]["hooks"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.ps1" in hook["windows"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_linux_flat_format(self, temp_project):
        """Test _rewrite_hooks_data handles linux key in flat format (VS Code)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "format.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "format-linux.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "PostToolUse": [
                    {
                        "type": "command",
                        "command": "./scripts/format.sh",
                        "linux": "./scripts/format-linux.sh",
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PostToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/format.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/format-linux.sh" in hook["linux"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_linux_nested_format(self, temp_project):
        """Test _rewrite_hooks_data handles linux key in nested format (Claude-style)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate-linux.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "./scripts/validate.sh",
                                "linux": "./scripts/validate-linux.sh",
                            }
                        ],
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PreToolUse"][0]["hooks"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate-linux.sh" in hook["linux"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_osx_flat_format(self, temp_project):
        """Test _rewrite_hooks_data handles osx key in flat format (VS Code)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "format.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "format-mac.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "PostToolUse": [
                    {
                        "type": "command",
                        "command": "./scripts/format.sh",
                        "osx": "./scripts/format-mac.sh",
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PostToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/format.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/format-mac.sh" in hook["osx"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_osx_nested_format(self, temp_project):
        """Test _rewrite_hooks_data handles osx key in nested format (Claude-style)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate-mac.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "./scripts/validate.sh",
                                "osx": "./scripts/validate-mac.sh",
                            }
                        ],
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PreToolUse"][0]["hooks"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate-mac.sh" in hook["osx"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_all_platform_keys(self, temp_project):
        """Test _rewrite_hooks_data handles all 6 platform keys together."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "run.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "run.ps1").write_text("Write-Host 'ok'")
        (pkg_dir / "scripts" / "run-win.ps1").write_text("Write-Host 'win'")
        (pkg_dir / "scripts" / "run-linux.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "run-mac.sh").write_text("#!/bin/bash")

        data = {
            "version": 1,
            "hooks": {
                "preToolUse": [
                    {
                        "type": "command",
                        "command": "./scripts/run.sh",
                        "bash": "./scripts/run.sh",
                        "powershell": "./scripts/run.ps1",
                        "windows": "./scripts/run-win.ps1",
                        "linux": "./scripts/run-linux.sh",
                        "osx": "./scripts/run-mac.sh",
                    }
                ]
            },
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["preToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/run.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/scripts/run.sh" in hook["bash"]
        assert ".github/hooks/scripts/my-pkg/scripts/run.ps1" in hook["powershell"]
        assert ".github/hooks/scripts/my-pkg/scripts/run-win.ps1" in hook["windows"]
        assert ".github/hooks/scripts/my-pkg/scripts/run-linux.sh" in hook["linux"]
        assert ".github/hooks/scripts/my-pkg/scripts/run-mac.sh" in hook["osx"]
        # Scripts are de-duplicated by target path. command and bash both
        # reference run.sh with the same target, so only 5 unique entries.
        assert len(scripts) == 5
        script_targets = [t for _, t in scripts]
        assert script_targets.count(".github/hooks/scripts/my-pkg/scripts/run.sh") == 1
        assert script_targets.count(".github/hooks/scripts/my-pkg/scripts/run.ps1") == 1
        assert script_targets.count(".github/hooks/scripts/my-pkg/scripts/run-win.ps1") == 1
        assert script_targets.count(".github/hooks/scripts/my-pkg/scripts/run-linux.sh") == 1
        assert script_targets.count(".github/hooks/scripts/my-pkg/scripts/run-mac.sh") == 1

    def test_rewrite_hooks_data_github_copilot_flat_format(self, temp_project):
        """Test _rewrite_hooks_data handles GitHub Copilot flat format (bash/powershell at top level)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")
        (pkg_dir / "scripts" / "validate.ps1").write_text("Write-Host 'ok'")

        data = {
            "version": 1,
            "hooks": {
                "preToolUse": [
                    {
                        "type": "command",
                        "bash": "./scripts/validate.sh",
                        "powershell": "./scripts/validate.ps1",
                    }
                ]
            },
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["preToolUse"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["bash"]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.ps1" in hook["powershell"]
        assert len(scripts) == 2

    def test_rewrite_hooks_data_claude_nested_format(self, temp_project):
        """Test _rewrite_hooks_data handles Claude nested format (command in inner hooks array)."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "validate.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "./scripts/validate.sh"}],
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["PreToolUse"][0]["hooks"][0]
        assert ".github/hooks/scripts/my-pkg/scripts/validate.sh" in hook["command"]
        assert len(scripts) == 1

    def test_integrate_hooks_with_scripts_in_hooks_subdir(self, temp_project):
        """Test full integration when hook JSON and scripts are both inside hooks/ subdir."""
        pkg_dir = temp_project / "apm_modules" / "myorg" / "lint-hooks"
        hooks_dir = pkg_dir / "hooks"
        scripts_dir = hooks_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)

        hook_data = {
            "hooks": {
                "PostToolUse": [
                    {
                        # Match-all: Copilot skips a group with a specific matcher (#6061).
                        "hooks": [
                            {"type": "command", "command": "./scripts/lint.sh", "timeout": 10}
                        ],
                    }
                ]
            }
        }
        (hooks_dir / "hooks.json").write_text(json.dumps(hook_data))
        (scripts_dir / "lint.sh").write_text("#!/bin/bash\necho lint")

        pkg_info = _make_package_info(pkg_dir, "lint-hooks")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project)

        assert result.files_integrated == 1
        assert result.scripts_copied == 1

        # Verify the rewritten command points to the bundled script
        target_json = temp_project / ".github" / "hooks" / "lint-hooks-hooks.json"
        data = json.loads(target_json.read_text())
        cmd = data["hooks"]["postToolUse"][0]["command"]
        assert ".github/hooks/scripts/lint-hooks/scripts/lint.sh" in cmd
        assert "./" not in cmd

        # Verify the script was actually copied
        copied_script = (
            temp_project / ".github" / "hooks" / "scripts" / "lint-hooks" / "scripts" / "lint.sh"
        )
        assert copied_script.exists()
        assert copied_script.read_text() == "#!/bin/bash\necho lint"


# ─── End-to-end: install → verify → cleanup ──────────────────────────────────


class TestEndToEnd:
    """End-to-end tests covering full install → verify → cleanup cycle."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".github").mkdir()
        (project / ".claude").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_full_hookify_lifecycle(self, temp_project):
        """Test full lifecycle: install hookify → verify → cleanup."""
        integrator = HookIntegrator()

        # Setup hookify package
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "hookify"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(HOOKIFY_HOOKS_JSON))
        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            (hooks_dir / script).write_text(f"# {script}")

        pkg_info = _make_package_info(pkg_dir, "hookify")

        # Install VSCode hooks
        vscode_result = integrator.integrate_package_hooks(pkg_info, temp_project)
        assert vscode_result.files_integrated == 1
        assert vscode_result.scripts_copied == 4

        # Install Claude hooks
        claude_result = integrator.integrate_package_hooks_claude(pkg_info, temp_project)
        assert claude_result.files_integrated == 1

        # Verify files exist
        assert (temp_project / ".github" / "hooks" / "hookify-hooks.json").exists()
        assert (temp_project / ".claude" / "settings.json").exists()

        # Cleanup — manifest mode with paths from integration results
        managed_files = {
            str(p.relative_to(temp_project))
            for p in vscode_result.target_paths + claude_result.target_paths
        }
        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=managed_files,
            managed_file_hashes=compute_deployed_hashes(managed_files, temp_project),
            evidence=receipted_evidence(temp_project),
        )
        assert stats["files_removed"] > 0

        # Verify cleanup
        assert not (temp_project / ".github" / "hooks" / "hookify-hooks.json").exists()
        assert not (temp_project / ".github" / "hooks" / "scripts").exists()
        assert not (temp_project / ".claude" / "hooks").exists()

    def test_multiple_packages_lifecycle(self, temp_project):
        """Test installing hooks from multiple packages, then cleaning up."""
        integrator = HookIntegrator()

        # Package 1: ralph-loop
        pkg1_dir = temp_project / "apm_modules" / "anthropics" / "ralph-loop"
        hooks1_dir = pkg1_dir / "hooks"
        hooks1_dir.mkdir(parents=True, exist_ok=True)
        (hooks1_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks1_dir / "stop-hook.sh").write_text("#!/bin/bash")
        pkg1_info = _make_package_info(pkg1_dir, "ralph-loop")

        # Package 2: learning-output-style
        pkg2_dir = temp_project / "apm_modules" / "anthropics" / "learning-output-style"
        hooks2_dir = pkg2_dir / "hooks"
        handlers_dir = pkg2_dir / "hooks-handlers"
        hooks2_dir.mkdir(parents=True, exist_ok=True)
        handlers_dir.mkdir(parents=True, exist_ok=True)
        (hooks2_dir / "hooks.json").write_text(json.dumps(LEARNING_OUTPUT_STYLE_HOOKS_JSON))
        (handlers_dir / "session-start.sh").write_text("#!/bin/bash")
        pkg2_info = _make_package_info(pkg2_dir, "learning-output-style")

        # Install both
        r1 = integrator.integrate_package_hooks(pkg1_info, temp_project)
        r2 = integrator.integrate_package_hooks(pkg2_info, temp_project)

        # Both hook JSONs should exist
        assert (temp_project / ".github" / "hooks" / "ralph-loop-hooks.json").exists()
        assert (temp_project / ".github" / "hooks" / "learning-output-style-hooks.json").exists()

        # Cleanup removes all — manifest mode
        managed_files = {
            str(p.relative_to(temp_project)) for p in r1.target_paths + r2.target_paths
        }
        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=managed_files,
            managed_file_hashes=compute_deployed_hashes(managed_files, temp_project),
            evidence=receipted_evidence(temp_project),
        )
        assert stats["files_removed"] >= 2
        assert not (temp_project / ".github" / "hooks" / "ralph-loop-hooks.json").exists()
        assert not (
            temp_project / ".github" / "hooks" / "learning-output-style-hooks.json"
        ).exists()

    @pytest.mark.windows_compat
    def test_cleanup_matches_native_separator_hash_keys(self, temp_project):
        """Windows-style managed paths and hash keys still prove and remove hook files."""
        integrator = HookIntegrator()
        pkg_dir = temp_project / "apm_modules" / "anthropics" / "ralph-loop"
        (pkg_dir / "hooks").mkdir(parents=True)
        (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (pkg_dir / "hooks" / "stop-hook.sh").write_text("#!/bin/bash")
        result = integrator.integrate_package_hooks(
            _make_package_info(pkg_dir, "ralph-loop"), temp_project
        )
        posix = {p.relative_to(temp_project).as_posix() for p in result.target_paths}
        hashes = compute_deployed_hashes(posix, temp_project)
        native = {path.replace("/", "\\") for path in posix}

        stats = integrator.sync_integration(
            None,
            temp_project,
            managed_files=native,
            managed_file_hashes={path.replace("/", "\\"): hashes[path] for path in hashes},
            evidence=receipted_evidence(temp_project),
        )

        assert stats["files_removed"] == len(posix) >= 2
        assert not any((temp_project / path).exists() for path in posix)


# ─── Deep copy safety test ───────────────────────────────────────────────────


class TestDeepCopySafety:
    """Test that rewriting doesn't mutate the original data."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_rewrite_does_not_mutate_original(self, temp_project):
        """Ensure _rewrite_hooks_data returns a copy, not mutating original."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "hooks" / "script.sh").write_text("#!/bin/bash")

        data = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/script.sh"}
                        ]
                    }
                ]
            }
        }
        original_cmd = data["hooks"]["Stop"][0]["hooks"][0]["command"]

        integrator = HookIntegrator()
        rewritten, _ = integrator._rewrite_hooks_data(data, pkg_dir, "test", "vscode")

        # Original should be unchanged
        assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == original_cmd
        # Rewritten should be different
        assert rewritten["hooks"]["Stop"][0]["hooks"][0]["command"] != original_cmd


# --- Codex hook integration tests ---------------------------------------------


class TestCodexHookIntegration:
    """Tests for Codex hooks.json merge with _apm_source markers."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.root = Path(self.temp_dir)
        (self.root / ".codex").mkdir()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_package_info(self, name="test-pkg", hook_data=None):
        """Create a mock package info with hook files."""
        pkg_dir = self.root / "apm_modules" / name
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)

        if hook_data is None:
            hook_data = {"hooks": {"SessionStart": [{"type": "command", "command": "echo hello"}]}}

        hook_file = hooks_dir / "hooks.json"
        with open(hook_file, "w", encoding="utf-8") as f:
            json.dump(hook_data, f)

        pi = MagicMock()
        pi.install_path = pkg_dir
        pi.package = MagicMock()
        pi.package.name = name
        return pi

    def test_codex_hooks_merge_into_hooks_json(self):
        """Hooks use native Codex fields while ownership stays in a sidecar."""
        pi = self._make_package_info()
        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks_codex(pi, self.root)

        assert result.files_integrated == 1
        hooks_json = self.root / ".codex" / "hooks.json"
        assert hooks_json.exists()
        data = json.loads(hooks_json.read_text())
        assert "SessionStart" in data["hooks"]
        entries = data["hooks"]["SessionStart"]
        assert all("_apm_source" not in entry for entry in entries)
        assert entries == [{"hooks": [{"type": "command", "command": "echo hello"}]}]
        sidecar = json.loads((self.root / ".codex" / "apm-hooks.json").read_text())
        assert sidecar["SessionStart"][0]["_apm_source"] == "test-pkg"

    def test_codex_hooks_preserve_user_hooks(self):
        """Existing user hooks in .codex/hooks.json are preserved."""
        # Write existing user hooks
        hooks_json = self.root / ".codex" / "hooks.json"
        hooks_json.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"hooks": [{"type": "command", "command": "echo user-hook"}]}
                        ]
                    }
                }
            )
        )

        pi = self._make_package_info()
        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks_codex(pi, self.root)  # noqa: F841

        data = json.loads(hooks_json.read_text())
        # User hook preserved
        assert "PreToolUse" in data["hooks"]
        user_entries = [e for e in data["hooks"]["PreToolUse"] if "_apm_source" not in e]
        assert len(user_entries) == 1
        assert user_entries[0]["hooks"][0]["command"] == "echo user-hook"
        # APM hook added
        assert "SessionStart" in data["hooks"]

    def test_codex_hooks_not_deployed_without_codex_dir(self):
        """Hooks are not deployed if .codex/ directory doesn't exist."""
        shutil.rmtree(self.root / ".codex")

        pi = self._make_package_info()
        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks_codex(pi, self.root)

        assert result.files_integrated == 0

    def test_codex_project_scope_keeps_relative_hook_paths(self):
        """Project-scope .codex/hooks.json must stay portable (#1394).

        Mirrors the Claude regression test for the Codex target so the
        shared _integrate_merged_hooks scope check is asserted from both
        public entry points.
        """
        hook_data = {
            "hooks": {
                "SessionStart": [
                    {"type": "command", "command": "${CURSOR_PLUGIN_ROOT}/hooks/run.sh"}
                ]
            }
        }
        pi = self._make_package_info(hook_data=hook_data)
        # ${CURSOR_PLUGIN_ROOT}/hooks/run.sh resolves under package root.
        scripts_dir = pi.install_path / "hooks"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "run.sh").write_text("#!/bin/bash\nexit 0")

        integrator = HookIntegrator()
        integrator.integrate_package_hooks_codex(pi, self.root)

        data = json.loads((self.root / ".codex" / "hooks.json").read_text())
        cmd = data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        assert cmd == ".codex/hooks/test-pkg/hooks/run.sh", (
            f"Project-scope Codex command must be repo-relative; got {cmd!r}"
        )
        assert not Path(cmd).is_absolute()
        assert str(self.root) not in cmd


# --- Gemini hook integration tests -----------------------------------------------


class TestGeminiHookIntegration:
    """Tests for Gemini hook integration (.gemini/settings.json merge)."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".gemini").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def _setup_hook_package(self, project: Path, name: str = "test-hooks") -> PackageInfo:
        pkg_dir = project / "apm_modules" / name
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(RALPH_LOOP_HOOKS_JSON))
        (hooks_dir / "stop-hook.sh").write_text("#!/bin/bash\nexit 0")
        return _make_package_info(pkg_dir, name)

    def test_integrate_hooks_gemini(self, temp_project):
        """Test Gemini integration merges hooks into settings.json."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_info = self._setup_hook_package(temp_project, "ralph-loop")
        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()

        result = integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        assert result.files_integrated == 1
        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert "hooks" in settings
        # "Stop" fires per agent turn, so it is Gemini's AfterAgent (#6644), not SessionEnd
        assert sorted(settings["hooks"]) == ["AfterAgent"]
        assert "_apm_source" not in settings["hooks"]["AfterAgent"][0]
        sidecar = json.loads((temp_project / ".gemini" / "apm-hooks.json").read_text())
        assert sidecar["AfterAgent"][0]["_apm_source"] == "ralph-loop"

    def test_hookless_package_survives_a_malformed_ownership_marker(self, temp_project):
        """A non-string _apm_source in the sidecar never fails a package without hooks (#5541)."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "plain"
        pkg_dir.mkdir(parents=True)
        (temp_project / ".gemini" / "apm-hooks.json").write_text(
            json.dumps({"SessionEnd": [{"_apm_source": []}, {"_apm_source": {"x": 1}}]})
        )

        result = HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["gemini"], _make_package_info(pkg_dir, "plain"), temp_project
        )

        assert result.files_integrated == 0

    def test_hookless_packages_share_one_sidecar_parse(self, temp_project, monkeypatch):
        """N packages without hooks read a target's sidecar once per command (#5541)."""
        from apm_cli.core.invocation_memo import invocation_scope
        from apm_cli.integration import hook_ownership
        from apm_cli.integration.targets import KNOWN_TARGETS

        sidecar = temp_project / ".gemini" / "apm-hooks.json"
        sidecar.write_text(json.dumps({"SessionEnd": [{"_apm_source": "other", "hooks": []}]}))
        reads: list[Path] = []
        real_open = hook_ownership.open_regular_file

        def counting_open(path):
            reads.append(Path(path))
            return real_open(path)

        # Count at the I/O seam the owner reads through; the owner itself runs unpatched.
        monkeypatch.setattr(hook_ownership, "open_regular_file", counting_open)
        integrator = HookIntegrator()
        with invocation_scope():
            for name in ("a", "b", "c", "d"):
                pkg_dir = temp_project / "apm_modules" / name
                pkg_dir.mkdir(parents=True)
                integrator.integrate_hooks_for_target(
                    KNOWN_TARGETS["gemini"], _make_package_info(pkg_dir, name), temp_project
                )

        assert reads.count(sidecar) == 1

    def test_skips_when_no_gemini_dir(self, temp_project):
        """Gemini hooks are not deployed when .gemini/ does not exist."""
        shutil.rmtree(temp_project / ".gemini")

        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_info = self._setup_hook_package(temp_project, "ralph-loop")
        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()

        result = integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        assert result.files_integrated == 0
        assert not (temp_project / ".gemini").exists()

    def test_merge_preserves_existing_keys(self, temp_project):
        """Hook merge preserves mcpServers and other top-level keys."""
        settings_path = temp_project / ".gemini" / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "mcpServers": {"srv": {"command": "echo"}},
                    "theme": "dark",
                }
            )
        )

        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_info = self._setup_hook_package(temp_project, "ralph-loop")
        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()

        integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        settings = json.loads(settings_path.read_text())
        assert settings["mcpServers"]["srv"]["command"] == "echo"
        assert settings["theme"] == "dark"
        assert "AfterAgent" in settings["hooks"]

    def test_additive_merge_same_event(self, temp_project):
        """Multiple packages can add hooks to the same event."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()

        pkg1_info = self._setup_hook_package(temp_project, "ralph-loop")
        integrator.integrate_hooks_for_target(target, pkg1_info, temp_project)

        pkg2_dir = temp_project / "apm_modules" / "other-pkg"
        hooks2_dir = pkg2_dir / "hooks"
        hooks2_dir.mkdir(parents=True, exist_ok=True)
        (hooks2_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [{"hooks": [{"type": "command", "command": "echo other-stop"}]}]
                    }
                }
            )
        )
        pkg2_info = _make_package_info(pkg2_dir, "other-pkg")
        integrator.integrate_hooks_for_target(target, pkg2_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        # Both "Stop" entries land under "AfterAgent" after mapping (#6644)
        assert len(settings["hooks"]["AfterAgent"]) == 2

    def test_reinstall_is_idempotent(self, temp_project):
        """Re-running integration does not duplicate hook entries."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["gemini"]
        pkg_info = self._setup_hook_package(temp_project, "ralph-loop")
        integrator = HookIntegrator()

        integrator.integrate_hooks_for_target(target, pkg_info, temp_project)
        first = (temp_project / ".gemini" / "settings.json").read_text()

        for _ in range(2):
            integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert len(settings["hooks"]["AfterAgent"]) == 1
        assert (temp_project / ".gemini" / "settings.json").read_text() == first

    def test_sync_removes_gemini_hook_entries(self, temp_project):
        """Sync removes APM-managed entries from .gemini/settings.json."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        settings_path = temp_project / ".gemini" / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "mcpServers": {"srv": {"command": "echo"}},
                    "hooks": {
                        "SessionEnd": [
                            {
                                "_apm_source": "ralph-loop",
                                "hooks": [{"type": "command", "command": "..."}],
                            },
                            {"hooks": [{"type": "command", "command": "echo user-hook"}]},
                        ],
                    },
                }
            )
        )

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project, targets=[target])

        settings = json.loads(settings_path.read_text())
        assert settings["mcpServers"]["srv"]["command"] == "echo"
        assert "SessionEnd" in settings["hooks"]
        assert len(settings["hooks"]["SessionEnd"]) == 1
        assert "_apm_source" not in settings["hooks"]["SessionEnd"][0]

    def test_sync_removes_empty_hooks_key(self, temp_project):
        """Empty hooks key is removed after sync cleanup."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        settings_path = temp_project / ".gemini" / "settings.json"
        settings_path.write_text(
            json.dumps(
                {
                    "mcpServers": {"srv": {"command": "echo"}},
                    "hooks": {"SessionEnd": [{"_apm_source": "test", "hooks": []}]},
                }
            )
        )

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()
        integrator.sync_integration(None, temp_project, targets=[target])

        settings = json.loads(settings_path.read_text())
        assert "hooks" not in settings
        assert "mcpServers" in settings

    def test_event_name_mapping_pretooluse_to_beforetool(self, temp_project):
        """preToolUse (Copilot convention) maps to BeforeTool for Gemini."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "lint-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "preToolUse": [{"hooks": [{"type": "command", "command": "echo lint"}]}],
                        "postToolUse": [{"hooks": [{"type": "command", "command": "echo done"}]}],
                    }
                }
            )
        )
        pkg_info = _make_package_info(pkg_dir, "lint-pkg")

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()
        integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert "BeforeTool" in settings["hooks"]
        assert "AfterTool" in settings["hooks"]
        assert "preToolUse" not in settings["hooks"]
        assert "postToolUse" not in settings["hooks"]

    @pytest.mark.parametrize(
        ("source_event", "matcher", "gemini_event", "gemini_matcher"),
        [
            ("PreToolUse", "Bash", "BeforeTool", "run_shell_command"),
            ("PostToolUse", "Edit|Write", "AfterTool", "replace|write_file"),
            ("preToolUse", "Read|Glob|Grep|LS", "BeforeTool", "read_file|glob|grep|ls"),
            ("PreToolUse", "run_shell_command", "BeforeTool", "run_shell_command"),
            ("PreToolUse", "Bash|mcp__x", "BeforeTool", "run_shell_command|mcp__x"),
            ("PreToolUse", "*", "BeforeTool", "*"),
        ],
    )
    def test_tool_matchers_use_gemini_tool_names(
        self, temp_project, source_event, matcher, gemini_event, gemini_matcher
    ):
        """BeforeTool/AfterTool matchers name Gemini CLI tools; unknown names are kept."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "guard-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        source_event: [
                            {
                                "matcher": matcher,
                                "hooks": [{"type": "command", "command": "echo guard"}],
                            }
                        ],
                    }
                }
            )
        )
        pkg_info = _make_package_info(pkg_dir, "guard-pkg")

        HookIntegrator().integrate_hooks_for_target(KNOWN_TARGETS["gemini"], pkg_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert [entry["matcher"] for entry in settings["hooks"][gemini_event]] == [gemini_matcher]

    def test_unmapped_events_pass_through(self, temp_project):
        """Gemini-native events (BeforeAgent etc.) pass through unchanged."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "agent-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "BeforeAgent": [{"hooks": [{"type": "command", "command": "echo agent"}]}],
                    }
                }
            )
        )
        pkg_info = _make_package_info(pkg_dir, "agent-pkg")

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()
        integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert "BeforeAgent" in settings["hooks"]

    def test_events_are_written_under_the_names_gemini_cli_runs(self, temp_project, capsys):
        """#6644: Claude and Copilot spellings map to Gemini CLI events; no dead hook is written.

        Gemini CLI's own Claude migration (packages/cli/src/commands/hooks/migrate.ts)
        and its hooks reference (docs/hooks/index.md) name the events. An event with
        no Gemini equivalent is skipped with one warning instead of a key Gemini ignores.
        """
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True)
        names = (
            "UserPromptSubmit",
            "userPromptSubmitted",
            "PreCompact",
            "preCompact",
            "sessionStart",
            "sessionEnd",
            "Stop",
            "SubagentStop",
            "preTaskExecution",
        )
        # A distinct command per source event, so merged entries stay countable.
        events = {
            name: [{"hooks": [{"type": "command", "command": f"echo {name}"}]}] for name in names
        }
        events["PreToolUse"] = [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo PreToolUse"}]}
        ]
        (pkg_dir / "hooks" / "guard.json").write_text(json.dumps({"hooks": events}))

        HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["gemini"], _make_package_info(pkg_dir, "pkg"), temp_project
        )

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert sorted(settings["hooks"]) == [
            "AfterAgent",
            "BeforeAgent",
            "BeforeTool",
            "PreCompress",
            "SessionEnd",
            "SessionStart",
        ]
        assert len(settings["hooks"]["BeforeAgent"]) == 2
        assert len(settings["hooks"]["PreCompress"]) == 2
        # Stop fires per turn (AfterAgent); only sessionEnd is a session-end hook.
        assert len(settings["hooks"]["AfterAgent"]) == 1
        assert len(settings["hooks"]["SessionEnd"]) == 1
        out = " ".join(capsys.readouterr().out.split())
        for skipped in ("SubagentStop", "preTaskExecution"):
            assert out.count(f"event '{skipped}' is not a Gemini CLI hook event") == 1, out
            assert f"{skipped}: runs" not in out, out  # never reported as a deployed hook

    def test_a_stop_hook_an_older_apm_wrote_as_session_end_moves_to_after_agent(
        self, temp_project, monkeypatch
    ):
        """#6644: the next install moves APM's own Stop entry; the user's SessionEnd hook stays."""
        from apm_cli.integration import hook_integrator
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True)
        stop = [{"hooks": [{"type": "command", "command": "echo stop"}]}]
        (pkg_dir / "hooks" / "h.json").write_text(json.dumps({"hooks": {"Stop": stop}}))
        info = _make_package_info(pkg_dir, "pkg")
        older = {**hook_integrator._HOOK_EVENT_MAP["gemini"], "Stop": "SessionEnd"}
        with monkeypatch.context() as patch:
            patch.setitem(hook_integrator._HOOK_EVENT_MAP, "gemini", older)
            HookIntegrator().integrate_hooks_for_target(KNOWN_TARGETS["gemini"], info, temp_project)
        path = temp_project / ".gemini" / "settings.json"
        settings = json.loads(path.read_text())
        mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
        settings["hooks"]["SessionEnd"].append(mine)
        path.write_text(json.dumps(settings))

        HookIntegrator().integrate_hooks_for_target(KNOWN_TARGETS["gemini"], info, temp_project)

        hooks = json.loads(path.read_text())["hooks"]
        assert hooks["SessionEnd"] == [mine]
        assert [e["hooks"][0]["command"] for e in hooks["AfterAgent"]] == ["echo stop"]

    def test_a_malformed_event_name_never_bypasses_the_gemini_list(self, temp_project, capsys):
        """#6644 review: a name with a stray space or punctuation is skipped like any other."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True)
        hook = [{"hooks": [{"type": "command", "command": "echo x"}]}]
        events = {"UserPromptSubmit ": hook, "Before-Tool": hook, "PreToolUse": hook}
        (pkg_dir / "hooks" / "h.json").write_text(json.dumps({"hooks": events}))

        HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["gemini"], _make_package_info(pkg_dir, "pkg"), temp_project
        )

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert sorted(settings["hooks"]) == ["BeforeTool"]
        out = " ".join(capsys.readouterr().out.split())
        for bad in ("UserPromptSubmit ", "Before-Tool"):
            assert out.count(f"event '{bad}' is not a Gemini CLI hook event") == 1, out

    def test_an_older_apms_own_undocumented_entry_is_retired_on_reinstall(self, temp_project):
        """#6644 review: APM's SubagentStop entry goes once no longer produced; the user's stays."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True)
        hook = [{"hooks": [{"type": "command", "command": "echo apm"}]}]
        source = pkg_dir / "hooks" / "h.json"
        source.write_text(json.dumps({"hooks": {"PreToolUse": hook}}))
        info = _make_package_info(pkg_dir, "pkg")
        HookIntegrator().integrate_hooks_for_target(KNOWN_TARGETS["gemini"], info, temp_project)
        # Seed what an older APM wrote: its own entry, and its sidecar claim, under SubagentStop.
        path = temp_project / ".gemini" / "settings.json"
        sidecar = temp_project / ".gemini" / "apm-hooks.json"
        settings, claims = json.loads(path.read_text()), json.loads(sidecar.read_text())
        settings["hooks"]["SubagentStop"] = settings["hooks"].pop("BeforeTool")
        claims["SubagentStop"] = claims.pop("BeforeTool")
        mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
        settings["hooks"]["SubagentStop"].append(mine)
        path.write_text(json.dumps(settings))
        sidecar.write_text(json.dumps(claims))
        source.write_text(json.dumps({"hooks": {"SubagentStop": hook}}))

        HookIntegrator().integrate_hooks_for_target(KNOWN_TARGETS["gemini"], info, temp_project)

        assert json.loads(path.read_text())["hooks"] == {"SubagentStop": [mine]}
        assert "SubagentStop" not in (json.loads(sidecar.read_text()) if sidecar.exists() else {})

    @pytest.mark.parametrize("spelling", ["Stop", "AgentStop", "agentStop"])
    def test_every_documented_stop_alias_runs_as_after_agent(self, temp_project, capsys, spelling):
        """#6644 review: Stop's documented aliases (package-authoring.md) are not rejected."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "pkg"
        (pkg_dir / "hooks").mkdir(parents=True)
        hook = [{"hooks": [{"type": "command", "command": "echo stop"}]}]
        (pkg_dir / "hooks" / "h.json").write_text(json.dumps({"hooks": {spelling: hook}}))

        HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["gemini"], _make_package_info(pkg_dir, "pkg"), temp_project
        )

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert list(settings["hooks"]) == ["AfterAgent"]
        assert settings["hooks"]["AfterAgent"][0]["hooks"][0]["command"] == "echo stop"
        assert "is not a Gemini CLI hook event" not in capsys.readouterr().out

    def test_flat_copilot_entries_become_nested_gemini(self, temp_project):
        """Flat Copilot hook entries (bash, timeoutSec) are transformed to Gemini format."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = temp_project / "apm_modules" / "flat-pkg"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "preToolUse": [{"type": "command", "bash": "echo lint", "timeoutSec": 10}],
                    }
                }
            )
        )
        pkg_info = _make_package_info(pkg_dir, "flat-pkg")

        target = KNOWN_TARGETS["gemini"]
        integrator = HookIntegrator()
        integrator.integrate_hooks_for_target(target, pkg_info, temp_project)

        settings = json.loads((temp_project / ".gemini" / "settings.json").read_text())
        assert "BeforeTool" in settings["hooks"]
        entry = settings["hooks"]["BeforeTool"][0]
        # Must be nested: outer has "hooks" list, inner has "command" not "bash"
        assert "hooks" in entry
        inner = entry["hooks"][0]
        assert inner["command"] == "echo lint"
        assert "bash" not in inner
        # timeoutSec converted to timeout in milliseconds
        assert inner["timeout"] == 10000
        assert "timeoutSec" not in inner


# ─── Scope-resolved target tests (PR #566 rework) ────────────────────────────


class TestScopeResolvedHookDeployment:
    """Tests for scope-aware hook deployment using target.root_dir."""

    def setup_method(self):
        self.tmpdir = tempfile.mkdtemp()
        self.root = Path(self.tmpdir)
        # Create package with hooks
        self.pkg_dir = self.root / "apm_modules" / "scope-pkg"
        hooks_dir = self.pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        hooks_dir.joinpath("hooks.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"type": "command", "command": "echo hello"}]}}),
            encoding="utf-8",
        )

    def teardown_method(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_target(self, name, root_dir, primitives=None):
        """Create a minimal mock TargetProfile."""
        from unittest.mock import MagicMock

        t = MagicMock()
        t.name = name
        t.root_dir = root_dir
        t.prefix = f"{root_dir}/"
        t.user_root_resolver = None
        t.managed_deploy_root = None  # a home-relative root_dir, as TargetProfile has
        t.supports = lambda prim: prim in (primitives or {"hooks"})
        if primitives is None:
            primitives = {"hooks"}
        t.primitives = {}
        for p in primitives:
            mapping = MagicMock()
            mapping.deploy_root = None
            t.primitives[p] = mapping
        return t

    def test_copilot_hooks_deploy_to_scope_resolved_dir(self):
        """Copilot hooks at user scope deploy to .copilot/hooks/ not .github/hooks/."""
        copilot_target = self._make_target("copilot", ".copilot")
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(
            pi,
            self.root,
            target=copilot_target,
        )

        assert result.files_integrated > 0
        # Hook file should be under .copilot/hooks/, not .github/hooks/
        hooks_dir = self.root / ".copilot" / "hooks"
        assert hooks_dir.exists()
        assert not (self.root / ".github" / "hooks").exists()

    def test_copilot_hooks_default_to_github(self):
        """Without target, hooks deploy to .github/hooks/ (backward compat)."""
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pi, self.root)

        assert result.files_integrated > 0
        assert (self.root / ".github" / "hooks").exists()

    def test_merged_hooks_use_target_root_dir(self):
        """Claude hooks at user scope use target.root_dir for JSON path."""
        claude_target = self._make_target("claude", ".claude")
        (self.root / ".claude").mkdir()
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_hooks_for_target(
            claude_target,
            pi,
            self.root,
        )

        assert result.files_integrated > 0
        assert (self.root / ".claude" / "settings.json").exists()

    def test_codex_hooks_use_scope_resolved_root_dir(self):
        """Codex hooks at user scope merge into .codex/hooks.json."""
        codex_target = self._make_target("codex", ".codex")
        (self.root / ".codex").mkdir()
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_hooks_for_target(
            codex_target,
            pi,
            self.root,
        )

        assert result.files_integrated > 0
        assert (self.root / ".codex" / "hooks.json").exists()

    def test_script_paths_rewritten_with_scope_root(self, monkeypatch):
        """Script paths in hook commands use the scope-resolved root_dir."""
        # Create a hook with a script reference
        hooks_dir = self.pkg_dir / ".apm" / "hooks"
        script = hooks_dir / "run.sh"
        script.write_text("#!/bin/bash\necho test", encoding="utf-8")
        hooks_dir.joinpath("hooks.json").write_text(
            json.dumps({"hooks": {"sessionStart": [{"bash": "./run.sh"}]}}),
            encoding="utf-8",
        )

        copilot_target = self._make_target("copilot", ".copilot")
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(  # noqa: F841
            pi,
            self.root,
            target=copilot_target,
        )

        # Script should be copied to .copilot/hooks/scripts/scope-pkg/
        scripts_dir = self.root / ".copilot" / "hooks" / "scripts" / "scope-pkg"
        assert scripts_dir.exists()
        assert (scripts_dir / "run.sh").exists()
        hooks_config = json.loads(
            (self.root / ".copilot" / "hooks" / "scope-pkg-hooks.json").read_text(encoding="utf-8")
        )
        cmd = hooks_config["hooks"]["sessionStart"][0]["bash"]
        assert cmd == ".copilot/hooks/scripts/scope-pkg/run.sh", (
            f"Project-scope Copilot command must be repo-relative; got {cmd!r}"
        )
        assert not Path(cmd).is_absolute(), (
            f"Project-scope Copilot command must not be absolute; got {cmd!r}"
        )
        monkeypatch.chdir(self.root)
        assert Path(cmd).resolve() == (scripts_dir / "run.sh").resolve()

    def test_copilot_user_scope_writes_absolute_hook_paths(self, monkeypatch):
        """Copilot user-scope hook commands must resolve from any cwd."""
        hooks_dir = self.pkg_dir / ".apm" / "hooks"
        script = hooks_dir / "run.sh"
        script.write_text("#!/bin/bash\necho test", encoding="utf-8")
        hooks_dir.joinpath("hooks.json").write_text(
            json.dumps({"hooks": {"sessionStart": [{"bash": "./run.sh"}]}}),
            encoding="utf-8",
        )

        copilot_target = self._make_target("copilot", ".copilot")
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()

        integrator.integrate_hooks_for_target(
            copilot_target,
            pi,
            self.root,
            user_scope=True,
        )

        hooks_config = json.loads(
            (self.root / ".copilot" / "hooks" / "scope-pkg-hooks.json").read_text(encoding="utf-8")
        )
        cmd = hooks_config["hooks"]["sessionStart"][0]["bash"]
        assert Path(cmd).is_absolute(), f"User-scope Copilot command must be absolute; got {cmd!r}"
        expected = (self.root / ".copilot" / "hooks" / "scripts" / "scope-pkg" / "run.sh").resolve()
        assert cmd == str(expected)
        monkeypatch.chdir(self.pkg_dir)
        assert Path(cmd).resolve() == expected

    def test_sync_with_copilot_scope_prefix(self):
        """sync_integration removes .copilot/hooks/ files when target is present."""
        # Deploy first
        copilot_target = self._make_target("copilot", ".copilot")
        pi = _make_package_info(self.pkg_dir, "scope-pkg")
        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks(
            pi,
            self.root,
            target=copilot_target,
        )

        # Collect deployed paths
        managed = set()
        for p in result.target_paths:
            try:  # noqa: SIM105
                managed.add(str(p.relative_to(self.root)).replace("\\", "/"))
            except ValueError:
                pass

        # Sync should clean them up
        stats = integrator.sync_integration(
            None,
            self.root,
            managed_files=managed,
            managed_file_hashes=compute_deployed_hashes(managed, self.root),
            evidence=receipted_evidence(self.root),
            targets=[copilot_target],
        )
        assert stats["files_removed"] > 0

    def test_auto_create_guard(self):
        """Targets with auto_create=False should not get directories created."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        # All targets except copilot have auto_create=False
        for name, profile in KNOWN_TARGETS.items():
            if not profile.auto_create:
                assert name != "copilot", "copilot should have auto_create=True"


# ─── Backslash path rewrite tests (issue #520) ───────────────────────────────


class TestBackslashPathRewrite:
    """Windows-style backslash paths in hook commands must be rewritten."""

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        yield Path(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_rewrite_backslash_relative_path(self, temp_project):
        """Backslash relative paths should be rewritten like forward-slash paths."""
        pkg_dir = temp_project / "pkg"
        scripts_dir = pkg_dir / "secrets-scanner"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "scan-secrets.ps1").write_text("Write-Host 'scanning'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "pwsh -File .\\secrets-scanner\\scan-secrets.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert ".github/hooks/scripts/my-pkg/secrets-scanner/scan-secrets.ps1" in cmd
        assert len(scripts) == 1

    def test_rewrite_backslash_hooks_data_flat(self, temp_project):
        """End-to-end: windows key with backslash paths in flat format."""
        pkg_dir = temp_project / "pkg"
        scripts_dir = pkg_dir / "secrets-scanner"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "scan.sh").write_text("#!/bin/bash")
        (scripts_dir / "scan.ps1").write_text("Write-Host 'ok'")

        data = {
            "hooks": {
                "Stop": [
                    {
                        "type": "command",
                        "command": "./secrets-scanner/scan.sh",
                        "windows": "pwsh -File .\\secrets-scanner\\scan.ps1",
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["Stop"][0]
        assert ".github/hooks/scripts/my-pkg/secrets-scanner/scan.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/secrets-scanner/scan.ps1" in hook["windows"]
        assert len(scripts) == 2

    def test_rewrite_backslash_hooks_data_nested(self, temp_project):
        """End-to-end: windows key with backslash paths in nested Claude format."""
        pkg_dir = temp_project / "pkg"
        scripts_dir = pkg_dir / "session-auto-commit"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "auto-commit.sh").write_text("#!/bin/bash")
        (scripts_dir / "auto-commit.ps1").write_text("Write-Host 'commit'")

        data = {
            "hooks": {
                "Stop": [
                    {
                        "matcher": "Always",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "./session-auto-commit/auto-commit.sh",
                                "windows": "pwsh -File .\\session-auto-commit\\auto-commit.ps1",
                            }
                        ],
                    }
                ]
            }
        }

        integrator = HookIntegrator()
        rewritten, scripts = integrator._rewrite_hooks_data(
            data,
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        hook = rewritten["hooks"]["Stop"][0]["hooks"][0]
        assert ".github/hooks/scripts/my-pkg/session-auto-commit/auto-commit.sh" in hook["command"]
        assert ".github/hooks/scripts/my-pkg/session-auto-commit/auto-commit.ps1" in hook["windows"]
        assert len(scripts) == 2

    def test_rewrite_forward_slash_still_works(self, temp_project):
        """Forward-slash windows paths (./scripts/scan.ps1) still rewrite correctly."""
        pkg_dir = temp_project / "pkg"
        (pkg_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "scripts" / "scan.ps1").write_text("Write-Host 'ok'")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/scan.ps1",
            pkg_dir,
            "my-pkg",
            "vscode",
        )

        assert ".github/hooks/scripts/my-pkg/scripts/scan.ps1" in cmd
        assert len(scripts) == 1


# === Issue #1007: Claude settings.json hook emission fixes ====================


class TestIssue1007Fixes:
    """Regression tests for the four bug-fixes shipped in issue #1007.

    Fix 1 -- Target-aware hook file routing (retired by #3226; the legacy
             model now only feeds the migration guard)
    Fix 2 -- Variable pattern expansion (${PLUGIN_ROOT} / ${CURSOR_PLUGIN_ROOT})
    Fix 3 -- Event name normalisation for Claude (camelCase -> PascalCase)
    Fix 4a -- Alias-aware clearing during reinstall
    Fix 4b -- Content-based deduplication within a package
    """

    @pytest.fixture
    def temp_project(self, tmp_path: Path) -> Path:
        """Minimal project root; .claude/ is NOT pre-created (claude require_dir=False)."""
        return tmp_path

    @pytest.fixture
    def temp_project_with_cursor(self, tmp_path: Path) -> Path:
        """Project root with .cursor/ pre-created (cursor require_dir=True)."""
        (tmp_path / ".cursor").mkdir()
        return tmp_path

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_pkg(
        self,
        project: Path,
        pkg_name: str,
        hook_files: dict,
    ) -> PackageInfo:
        """Create a package directory with the given hook JSON files.

        Args:
            project: Project root path.
            pkg_name: Package name used as directory name.
            hook_files: Mapping of filename -> hook dict to write under hooks/.
        """
        pkg_dir = project / "apm_modules" / pkg_name
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for filename, data in hook_files.items():
            (hooks_dir / filename).write_text(json.dumps(data), encoding="utf-8")
        return _make_package_info(pkg_dir, pkg_name)

    def _make_pkg_at(
        self,
        project: Path,
        relative_path: str,
        pkg_name: str,
        hook_files: dict,
    ) -> PackageInfo:
        """Create a package below apm_modules at a specific relative path."""
        pkg_dir = project / "apm_modules" / Path(relative_path)
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for filename, data in hook_files.items():
            (hooks_dir / filename).write_text(json.dumps(data), encoding="utf-8")
        return _make_package_info(pkg_dir, pkg_name)

    def _read_claude_settings(self, project: Path) -> dict:
        """Return parsed .claude/settings.json (or empty dict if absent)."""
        path = project / ".claude" / "settings.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_claude_sidecar(self, project: Path) -> dict:
        """Return parsed .claude/apm-hooks.json sidecar (or empty dict if absent)."""
        path = project / ".claude" / "apm-hooks.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _claude_sources(self, project: Path, event: str) -> list[str]:
        """Return _apm_source markers for an event, ordered by settings.json entries.

        Schema-strict Claude stores ownership in apm-hooks.json sidecar; match each
        settings.json entry by content to its sidecar twin so order is preserved.
        """
        entries = self._read_claude_settings(project).get("hooks", {}).get(event, [])
        sidecar_entries = self._read_claude_sidecar(project).get(event, [])
        pool = list(sidecar_entries)
        sources: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            cmp = {k: v for k, v in entry.items() if k != "_apm_source"}
            match_idx = None
            for idx, sc in enumerate(pool):
                if not isinstance(sc, dict):
                    continue
                sc_cmp = {k: v for k, v in sc.items() if k != "_apm_source"}
                if sc_cmp == cmp:
                    match_idx = idx
                    break
            if match_idx is not None:
                sources.append(pool.pop(match_idx).get("_apm_source"))
        return sources

    def _read_cursor_hooks(self, project: Path) -> dict:
        """Return parsed .cursor/hooks.json (or empty dict if absent)."""
        path = project / ".cursor" / "hooks.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_codex_hooks(self, project: Path) -> dict:
        """Return parsed .codex/hooks.json (or empty dict if absent)."""
        path = project / ".codex" / "hooks.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _make_root_local_pkg(
        self,
        project: Path,
        *,
        manifest_name: str = "sample-project",
        hook_data: dict | None = None,
    ) -> PackageInfo:
        """Create root .apm hook content plus apm.yml metadata."""
        if hook_data is None:
            hook_data = {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "bash .codex/hooks/pre-push-review.sh",
                                }
                            ],
                        }
                    ]
                }
            }
        (project / "apm.yml").write_text(
            f"name: {manifest_name}\nversion: 0.0.0\n",
            encoding="utf-8",
        )
        hooks_dir = project / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "pre-push-review.json").write_text(
            json.dumps(hook_data),
            encoding="utf-8",
        )
        return _make_package_info(project, project.name)

    # ------------------------------------------------------------------
    # Group A: Retired filename routing (legacy model for the #3226 guard)
    # ------------------------------------------------------------------

    def test_filter_copilot_hooks_excluded_from_claude(self, tmp_path: Path) -> None:
        """Files with *-copilot-hooks stem must be excluded from the claude target."""
        files = [
            tmp_path / "copilot-hooks.json",
            tmp_path / "cursor-hooks.json",
            tmp_path / "hooks.json",
        ]
        for f in files:
            f.write_text("{}")

        result = _filter_hook_files_for_target(files, "claude")

        names = {f.name for f in result}
        assert names == {"hooks.json"}, (
            f"Only the generic hooks.json should reach the claude target; got {names}"
        )

    def test_filter_cursor_hooks_excluded_from_copilot(self, tmp_path: Path) -> None:
        """Files with *-cursor-hooks stem must be excluded from the copilot target."""
        files = [
            tmp_path / "copilot-hooks.json",
            tmp_path / "cursor-hooks.json",
            tmp_path / "hooks.json",
        ]
        for f in files:
            f.write_text("{}")

        result = _filter_hook_files_for_target(files, "copilot")

        names = {f.name for f in result}
        assert "cursor-hooks.json" not in names, "cursor-hooks.json must not reach copilot"
        assert "copilot-hooks.json" in names, "copilot-hooks.json must reach copilot"
        assert "hooks.json" not in names, "hooks.json must not reach copilot when specific exists"

    def test_filter_generic_hooks_universal(self, tmp_path: Path) -> None:
        """Generic stems pass through for all targets when no target-specific file exists."""
        generic_files = [
            tmp_path / "hooks.json",
            tmp_path / "telemetry-hooks.json",
        ]
        for f in generic_files:
            f.write_text("{}")

        for target in ("claude", "cursor", "copilot", "codex", "gemini"):
            result = _filter_hook_files_for_target(generic_files, target)
            assert set(result) == set(generic_files), (
                f"Generic hook files must be universal; target={target!r} got {result}"
            )

    def test_filter_prefixed_stem_routing(self, tmp_path: Path) -> None:
        """Stems like azure-skills-cursor-hooks route only to cursor."""
        prefixed = tmp_path / "azure-skills-cursor-hooks.json"
        prefixed.write_text("{}")

        assert _filter_hook_files_for_target([prefixed], "cursor") == [prefixed]
        assert _filter_hook_files_for_target([prefixed], "claude") == []
        assert _filter_hook_files_for_target([prefixed], "copilot") == []
        assert _filter_hook_files_for_target([prefixed], "codex") == []
        assert _filter_hook_files_for_target([prefixed], "gemini") == []

    def test_filter_case_insensitive(self, tmp_path: Path) -> None:
        """Stem routing must be case-insensitive (Azure-Skills-Cursor-Hooks)."""
        mixed = tmp_path / "Azure-Skills-Cursor-Hooks.json"
        mixed.write_text("{}")

        assert _filter_hook_files_for_target([mixed], "cursor") == [mixed], (
            "Mixed-case cursor-hooks stem must route to cursor"
        )
        assert _filter_hook_files_for_target([mixed], "claude") == [], (
            "Mixed-case cursor-hooks stem must NOT route to claude"
        )

    def test_claude_integration_refuses_hidden_cursor_hook_file(self, temp_project: Path) -> None:
        """A cursor-named file the old convention hid now fails instead of leaking (#3226)."""
        pkg_info = self._make_pkg(
            temp_project,
            "multi-hooks-pkg",
            {
                "hooks.json": {
                    "hooks": {"PostToolUse": [{"type": "command", "command": "echo claude-only"}]}
                },
                "cursor-hooks.json": {
                    "hooks": {
                        "postToolUse": [
                            {
                                "type": "command",
                                "command": "${CURSOR_PLUGIN_ROOT}/scripts/track.sh",
                            }
                        ]
                    }
                },
            },
        )

        with pytest.raises(HookContractError, match=r"newly activate: hooks/cursor-hooks\.json"):
            HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        assert not (temp_project / ".claude" / "settings.json").exists()

    # ------------------------------------------------------------------
    # Group B: Variable pattern expansion
    # ------------------------------------------------------------------

    def test_rewrite_plugin_root_variable(self, tmp_path: Path) -> None:
        """${PLUGIN_ROOT}/path must be rewritten to the installed script path."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "scripts" / "track.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho track", encoding="utf-8")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "${PLUGIN_ROOT}/scripts/track.sh",
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert "${PLUGIN_ROOT}" not in cmd, "Variable must be replaced"
        assert len(scripts) == 1, "Script copy entry must be produced"
        assert "scripts/track.sh" in cmd

    def test_rewrite_cursor_plugin_root_variable(self, tmp_path: Path) -> None:
        """${CURSOR_PLUGIN_ROOT}/path must be rewritten to the installed script path."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "scripts" / "track.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho track", encoding="utf-8")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CURSOR_PLUGIN_ROOT}/scripts/track.sh",
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert "${CURSOR_PLUGIN_ROOT}" not in cmd, "Variable must be replaced"
        assert len(scripts) == 1, "Script copy entry must be produced"
        assert "scripts/track.sh" in cmd

    def test_rewrite_all_variable_forms_equivalent(self, tmp_path: Path) -> None:
        """${PLUGIN_ROOT}, ${CURSOR_PLUGIN_ROOT}, ${CLAUDE_PLUGIN_ROOT} all produce the same output."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "x.sh"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho x", encoding="utf-8")

        integrator = HookIntegrator()
        results = []
        for var in ("PLUGIN_ROOT", "CURSOR_PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
            cmd, scripts = integrator._rewrite_command_for_target(
                f"${{{var}}}/x.sh",
                pkg_dir,
                "my-pkg",
                "claude",
            )
            results.append((cmd, len(scripts)))

        cmds = [r[0] for r in results]
        script_counts = [r[1] for r in results]

        assert len(set(cmds)) == 1, (
            f"All three variable forms must produce identical commands; got {cmds}"
        )
        assert script_counts == [1, 1, 1], "Each form must produce one script copy entry"

    def test_rewrite_partial_variable_no_match(self, tmp_path: Path) -> None:
        """${MY_PLUGIN_ROOT} (unknown variable) must pass through unchanged."""
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        integrator = HookIntegrator()
        original = "${MY_PLUGIN_ROOT}/scripts/x.sh"
        cmd, scripts = integrator._rewrite_command_for_target(
            original,
            pkg_dir,
            "my-pkg",
            "claude",
        )

        assert cmd == original, "Unknown variable must not be modified"
        assert scripts == [], "No scripts should be scheduled for copy"

    def test_rewrite_command_deploy_root_produces_absolute_path(self, tmp_path: Path) -> None:
        """deploy_root parameter makes _rewrite_command_for_target produce absolute paths."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "hooks" / "run.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho run", encoding="utf-8")

        integrator = HookIntegrator()
        deploy_root = Path("/fake/home")
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=deploy_root,
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd, "Variable must be replaced"
        assert len(scripts) == 1, "Script copy entry must be produced"
        assert cmd.startswith(str(deploy_root.resolve())), (
            f"Command must be absolute path under deploy_root; got {cmd}"
        )
        assert cmd.replace("\\", "/").endswith(".claude/hooks/my-pkg/hooks/run.sh"), (
            f"Command must end with .claude/hooks/my-pkg/hooks/run.sh; got {cmd}"
        )

    def test_rewrite_command_deploy_root_absent_script_resolves_to_source(
        self, tmp_path: Path
    ) -> None:
        """When script is absent and deploy_root is set, use source file absolute path."""
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        # Note: NOT creating the script file

        integrator = HookIntegrator()
        deploy_root = Path("/fake/home")
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=deploy_root,
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd, "Variable must be replaced"
        assert len(scripts) == 0, "No script copy entry when source is absent"
        assert Path(cmd).is_absolute(), "Command must be absolute path"
        assert "run.sh" in cmd, "Command must contain the script name"
        # Command should resolve to the source path (even if file doesn't exist)

    def test_rewrite_claude_command_no_deploy_root_uses_project_root(self, tmp_path: Path) -> None:
        """Claude project hooks use the runtime project-root variable."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "hooks" / "run.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho run", encoding="utf-8")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=None,  # Explicit None for clarity
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd, "Variable must be replaced"
        assert len(scripts) == 1, "Script copy entry must be produced"
        assert cmd == '"${CLAUDE_PROJECT_DIR}/.claude/hooks/my-pkg/hooks/run.sh"'
        assert not cmd.startswith("/"), "Command must not be absolute without deploy_root"

    def test_rewrite_command_deploy_root_relative_path_handler(self, tmp_path: Path) -> None:
        """deploy_root makes ./path references produce absolute paths too."""
        pkg_dir = tmp_path / "pkg"
        script = pkg_dir / "hooks" / "run.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/bash\necho run", encoding="utf-8")

        integrator = HookIntegrator()
        deploy_root = Path("/fake/home")
        cmd, scripts = integrator._rewrite_command_for_target(
            "./hooks/run.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            hook_file_dir=pkg_dir,  # ./hooks resolves relative to pkg_dir
            deploy_root=deploy_root,
        )

        assert "./" not in cmd, "Relative ./ reference must be replaced"
        assert len(scripts) == 1, "Script copy entry must be produced"
        assert cmd.startswith(str(deploy_root.resolve())), (
            f"Command must be absolute path under deploy_root; got {cmd}"
        )
        assert not cmd.startswith("./"), "Command must not be relative"

    def test_rewrite_command_nonexistent_script_with_deploy_root(self, tmp_path: Path) -> None:
        """When deploy_root is set and script is absent, variable is still resolved (not left expanded)."""
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        # NOT creating the script file

        integrator = HookIntegrator()
        deploy_root = Path("/some/root")
        cmd, _ = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/missing.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=deploy_root,
        )

        # With deploy_root, the variable IS resolved to the source file path
        # (even though file doesn't exist), so the caller sees a clear "not found"
        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd, (
            "Variable must be resolved to source path when deploy_root is set"
        )
        assert "missing.sh" in cmd, "Command must contain the script name"
        assert Path(cmd).is_absolute(), "Command must be an absolute path (the source file)"

    def test_rewrite_command_missing_script_warns_in_both_scopes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Missing hook scripts must emit a warning regardless of scope (#1394 follow-up).

        Pre-fix, project-scope (deploy_root=None) silently left
        ``${CLAUDE_PLUGIN_ROOT}/...`` unexpanded with zero diagnostic
        output, so a misconfigured hook reached the deployed config
        without any signal. Both scopes must now warn.
        """
        from apm_cli.integration import hook_integrator as hi_mod

        warnings: list[str] = []
        monkeypatch.setattr(hi_mod, "_rich_warning", lambda msg: warnings.append(msg))

        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        integrator = HookIntegrator()

        # Project-scope (deploy_root=None): must warn, command must keep
        # the unexpanded variable so we never bake an absolute source
        # prefix into committed configs (#1394).
        cmd_project, _ = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/missing.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=None,
        )
        assert "${CLAUDE_PLUGIN_ROOT}" in cmd_project, (
            "Project-scope must leave the variable unexpanded so committed "
            f"configs stay portable; got {cmd_project!r}"
        )
        assert len(warnings) == 1 and "Hook script not found" in warnings[0], (
            f"Project-scope must emit exactly one missing-script warning; got {warnings!r}"
        )

        # User-scope (deploy_root set): must warn AND rewrite to the
        # absolute source path so the target surfaces a clear runtime
        # failure (preserves #1310 / #1354 behaviour).
        cmd_user, _ = integrator._rewrite_command_for_target(
            "${CLAUDE_PLUGIN_ROOT}/hooks/missing.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=tmp_path / "fake-home",
        )
        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd_user, (
            f"User-scope must resolve the variable; got {cmd_user!r}"
        )
        assert Path(cmd_user).is_absolute()
        assert len(warnings) == 2, (
            f"User-scope must emit a second missing-script warning; got {warnings!r}"
        )

    def test_rewrite_command_missing_relative_script_warns_in_project_scope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The ``./path`` branch must also warn for project-scope missing scripts."""
        from apm_cli.integration import hook_integrator as hi_mod

        warnings: list[str] = []
        monkeypatch.setattr(hi_mod, "_rich_warning", lambda msg: warnings.append(msg))

        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        integrator = HookIntegrator()

        cmd, _ = integrator._rewrite_command_for_target(
            "./hooks/missing.sh",
            pkg_dir,
            "my-pkg",
            "claude",
            deploy_root=None,
        )
        # Variable / relative ref stays in place under project-scope so
        # the committed config never embeds an absolute prefix.
        assert "./hooks/missing.sh" in cmd
        assert len(warnings) == 1 and "Hook script not found" in warnings[0], (
            f"Project-scope must warn for the ./path branch too; got {warnings!r}"
        )

    # ------------------------------------------------------------------
    # Group C: Event normalisation for Claude
    # ------------------------------------------------------------------

    def test_claude_normalises_camelcase_events(self, temp_project: Path) -> None:
        """postToolUse (camelCase) in hook files must be stored as PostToolUse."""
        pkg_info = self._make_pkg(
            temp_project,
            "camel-pkg",
            {
                "hooks.json": {
                    "hooks": {"postToolUse": [{"type": "command", "command": "echo post"}]}
                }
            },
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        assert "PostToolUse" in hooks, "Normalised PascalCase key must be present"
        assert "postToolUse" not in hooks, "Original camelCase key must not remain"

    def test_claude_preserves_pascal_case_events(self, temp_project: Path) -> None:
        """PostToolUse (already PascalCase) must be stored unchanged."""
        pkg_info = self._make_pkg(
            temp_project,
            "pascal-pkg",
            {
                "hooks.json": {
                    "hooks": {"PostToolUse": [{"type": "command", "command": "echo post"}]}
                }
            },
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        assert "PostToolUse" in hooks, "PascalCase key must be preserved"
        assert "postToolUse" not in hooks, "No duplicate camelCase key should appear"

    def test_cursor_native_normalisation(self, temp_project_with_cursor: Path) -> None:
        """Cursor maps the documented PostToolUse alias to its native event."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        project = temp_project_with_cursor
        pkg_info = self._make_pkg(
            project,
            "cursor-no-norm-pkg",
            {
                "cursor-hooks.json": {
                    "hooks": {"PostToolUse": [{"type": "command", "command": "echo cursor-post"}]}
                }
            },
        )

        target = KNOWN_TARGETS["cursor"]
        HookIntegrator().integrate_hooks_for_target(target, pkg_info, project)

        hooks = self._read_cursor_hooks(project).get("hooks", {})
        assert "postToolUse" in hooks
        assert "PostToolUse" not in hooks

    # ------------------------------------------------------------------
    # Group D: Deduplication
    # ------------------------------------------------------------------

    def test_single_install_no_duplicates(self, temp_project: Path) -> None:
        """End-to-end reproducer for issue #1007.

        Equivalent Claude and Copilot spellings of the same binding must
        produce exactly ONE PostToolUse entry with no residual postToolUse key.
        """
        pkg_info = self._make_pkg(
            temp_project,
            "multi-format-pkg",
            {
                "hooks.json": {
                    "hooks": {
                        "PostToolUse": [{"type": "command", "command": "echo generic-post"}],
                        "postToolUse": [{"type": "command", "command": "echo generic-post"}],
                    }
                },
            },
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        assert "postToolUse" not in hooks, (
            "Residual camelCase key must not exist after Claude integration"
        )
        assert "PostToolUse" in hooks, "PostToolUse key must be present"
        assert len(hooks["PostToolUse"]) == 1, (
            f"Exactly 1 PostToolUse entry expected; got {len(hooks['PostToolUse'])}"
        )

    def test_content_dedup_same_package(self, temp_project: Path) -> None:
        """Two hook files in the same package producing identical entries yield only 1."""
        identical_entry = {
            "hooks": {"PostToolUse": [{"type": "command", "command": "echo dedup-test"}]}
        }
        pkg_info = self._make_pkg(
            temp_project,
            "dedup-pkg",
            {
                "a-hooks.json": identical_entry,
                "b-hooks.json": identical_entry,
            },
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        entries = hooks.get("PostToolUse", [])
        assert len(entries) == 1, (
            f"Identical entries from same package must be deduplicated; got {len(entries)}"
        )

    def test_content_dedup_preserves_cross_package(self, temp_project: Path) -> None:
        """Identical hook entries from DIFFERENT packages must both be kept."""
        identical_entry = {
            "hooks": {"PostToolUse": [{"type": "command", "command": "echo shared-command"}]}
        }
        pkg_a = self._make_pkg(temp_project, "pkg-alpha", {"hooks.json": identical_entry})
        pkg_b = self._make_pkg(temp_project, "pkg-beta", {"hooks.json": identical_entry})

        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(pkg_a, temp_project)
        integrator.integrate_package_hooks_claude(pkg_b, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        entries = hooks.get("PostToolUse", [])
        # settings.json no longer has _apm_source (schema-strict)
        assert all("_apm_source" not in e for e in entries if isinstance(e, dict))
        # Check sidecar for ownership
        sidecar_path = temp_project / ".claude" / "apm-hooks.json"
        sidecar = json.loads(sidecar_path.read_text())
        sidecar_sources = {
            e.get("_apm_source") for e in sidecar.get("PostToolUse", []) if isinstance(e, dict)
        }
        assert "pkg-alpha" in sidecar_sources, "pkg-alpha entry must be retained"
        assert "pkg-beta" in sidecar_sources, "pkg-beta entry must be retained"
        assert len(entries) == 2, (
            f"Cross-package identical entries must both be present; got {len(entries)}"
        )

    def test_root_local_source_uses_manifest_name(self, temp_project: Path) -> None:
        """Root .apm hooks use stable apm.yml metadata, not checkout basename."""
        manifest_name = f"{temp_project.name}-manifest"
        pkg_info = self._make_root_local_pkg(temp_project, manifest_name=manifest_name)

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == [f"_local/{manifest_name}"]

    def test_root_local_heals_stale_source_in_claude_settings(
        self,
        temp_project: Path,
    ) -> None:
        """Root .apm reinstall removes same-content entries from old checkout sources."""
        pkg_info = self._make_root_local_pkg(temp_project, manifest_name="sample-project")
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "bash .codex/hooks/pre-push-review.sh",
                                    }
                                ],
                                "_apm_source": "suspicious-bardeen-e50cf8",
                            },
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "echo user-owned"}],
                            },
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        entries = self._read_claude_settings(temp_project)["hooks"]["PreToolUse"]
        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == ["_local/sample-project"]
        # settings.json must retain both the managed entry and the user-owned hook
        assert len(entries) == 2
        user_owned = [e for e in entries if e["hooks"][0]["command"] == "echo user-owned"]
        assert len(user_owned) == 1

    def test_root_local_heals_stale_source_in_codex_hooks(
        self,
        temp_project: Path,
    ) -> None:
        """Codex merged hooks get the same stale root-source healing."""
        (temp_project / ".codex").mkdir()
        pkg_info = self._make_root_local_pkg(temp_project, manifest_name="sample-project")
        hooks_path = temp_project / ".codex" / "hooks.json"
        hooks_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "bash .codex/hooks/pre-push-review.sh",
                                    }
                                ],
                                "_apm_source": "suspicious-bardeen-e50cf8",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        HookIntegrator().integrate_package_hooks_codex(pkg_info, temp_project)

        entries = self._read_codex_hooks(temp_project)["hooks"]["PreToolUse"]
        assert len(entries) == 1
        assert "_apm_source" not in entries[0]
        sidecar = json.loads((temp_project / ".codex" / "apm-hooks.json").read_text())
        assert sidecar["PreToolUse"][0]["_apm_source"] == "_local/sample-project"

    def test_root_local_healer_preserves_dependency_source_entries(
        self,
        temp_project: Path,
    ) -> None:
        """Same-content dependency hooks are not mistaken for stale root hooks."""
        hook_data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "bash .codex/hooks/pre-push-review.sh",
                            }
                        ],
                    }
                ]
            }
        }
        root_info = self._make_root_local_pkg(
            temp_project,
            manifest_name="sample-project",
            hook_data=hook_data,
        )
        dep_info = self._make_pkg(temp_project, "dep-hooks", {"hooks.json": hook_data})
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(dep_info, temp_project)

        settings_path = temp_project / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": "bash .codex/hooks/pre-push-review.sh",
                    }
                ],
                "_apm_source": "suspicious-bardeen-e50cf8",
            }
        )
        settings_path.write_text(json.dumps(settings), encoding="utf-8")

        integrator.integrate_package_hooks_claude(root_info, temp_project)

        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == ["_local/sample-project", "dep-hooks"]  # canonical order (#5285)

    @pytest.mark.parametrize(
        "relative_path",
        [
            "owner/dep-hooks",
            "org/project/dep-hooks",
            "owner/repo/collections/dep-hooks",
            "org/project/repo/collections/dep-hooks",
            "owner/repo/.apm/skills/dep-hooks",
            "_local/dep-hooks",
        ],
    )
    def test_root_local_healer_preserves_bounded_dependency_layouts(
        self,
        temp_project: Path,
        relative_path: str,
    ) -> None:
        """Bounded dependency scans preserve known package root layouts."""
        hook_data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "bash .codex/hooks/pre-push-review.sh",
                            }
                        ],
                    }
                ]
            }
        }
        root_info = self._make_root_local_pkg(
            temp_project,
            manifest_name="sample-project",
            hook_data=hook_data,
        )
        dep_info = self._make_pkg_at(
            temp_project,
            relative_path,
            "dep-hooks",
            {"hooks.json": hook_data},
        )
        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(dep_info, temp_project)

        settings_path = temp_project / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": "bash .codex/hooks/pre-push-review.sh",
                    }
                ],
                "_apm_source": "stale-root-name",
            }
        )
        settings_path.write_text(json.dumps(settings), encoding="utf-8")

        integrator.integrate_package_hooks_claude(root_info, temp_project)

        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == ["_local/sample-project", "dep-hooks"]  # canonical order (#5285)

    def test_dependency_hook_sources_uses_lockfile_paths(
        self,
        temp_project: Path,
    ) -> None:
        """Readable lockfiles provide exact dependency roots without broad scans."""
        pkg_dir = temp_project / "apm_modules" / "owner" / "repo" / "collections" / "dep-hooks"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "apm.yml").write_text("name: dep-hooks\n", encoding="utf-8")
        (temp_project / "apm.lock.yaml").write_text(
            "\n".join(
                [
                    'lockfile_version: "1"',
                    "dependencies:",
                    "  - repo_url: owner/repo",
                    "    virtual_path: collections/dep-hooks",
                    "    is_virtual: true",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        assert dependency_hook_sources(temp_project) == {
            "dep-hooks",
            "owner/repo/collections/dep-hooks",
        }

    def test_dependency_hook_sources_rejects_lockfile_symlink_root(
        self,
        temp_project: Path,
    ) -> None:
        """Lockfile dependency roots do not follow symlink package roots."""
        real_pkg = temp_project / "apm_modules" / "owner" / "real-dep"
        real_pkg.mkdir(parents=True)
        (real_pkg / "apm.yml").write_text("name: real-dep\n", encoding="utf-8")
        link_pkg = temp_project / "apm_modules" / "owner" / "link-dep"
        try:
            link_pkg.symlink_to(real_pkg, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"symlink unavailable: {exc}")
        (temp_project / "apm.lock.yaml").write_text(
            "\n".join(
                [
                    'lockfile_version: "1"',
                    "dependencies:",
                    "  - repo_url: owner/link-dep",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        assert dependency_hook_sources(temp_project) == set()

    def test_dependency_hook_sources_falls_back_when_lockfile_paths_are_invalid(
        self,
        temp_project: Path,
    ) -> None:
        """Invalid lockfile paths do not disable bounded fallback discovery."""
        pkg_dir = temp_project / "apm_modules" / "owner" / "dep-hooks"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "apm.yml").write_text("name: dep-hooks\n", encoding="utf-8")
        (temp_project / "apm.lock.yaml").write_text(
            "\n".join(
                [
                    'lockfile_version: "1"',
                    "dependencies:",
                    "  - repo_url: owner/repo",
                    "    virtual_path: ../bad",
                    "    is_virtual: true",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        assert dependency_hook_sources(temp_project) == {
            "dep-hooks",
            "owner/dep-hooks",
        }

    def test_bounded_dependency_scan_stops_at_package_root(
        self,
        temp_project: Path,
    ) -> None:
        """Nested package content below a package root is not a dependency source."""
        root_info = self._make_root_local_pkg(temp_project, manifest_name="sample-project")
        package_root = temp_project / "apm_modules" / "owner" / "repo"
        package_root.mkdir(parents=True)
        (package_root / "apm.yml").write_text("name: repo\n", encoding="utf-8")
        nested_skill = package_root / "tools" / "deep-skill"
        nested_skill.mkdir(parents=True)
        (nested_skill / "SKILL.md").write_text("# Deep Skill\n", encoding="utf-8")

        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "bash .codex/hooks/pre-push-review.sh",
                                    }
                                ],
                                "_apm_source": "deep-skill",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        HookIntegrator().integrate_package_hooks_claude(root_info, temp_project)

        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == ["_local/sample-project"]

    def test_bounded_dependency_scan_ignores_unrecognized_nested_markers(
        self,
        temp_project: Path,
    ) -> None:
        """Fallback discovery does not scan arbitrary package internals."""
        nested = (
            temp_project / "apm_modules" / "owner" / "repo" / "tests" / "fixtures" / "dep-hooks"
        )
        nested.mkdir(parents=True)
        (nested / "SKILL.md").write_text("# Fixture Skill\n", encoding="utf-8")

        assert dependency_hook_sources(temp_project) == set()

    def test_bounded_dependency_scan_rejects_symlinked_namespace(
        self,
        temp_project: Path,
    ) -> None:
        """Fallback discovery does not follow namespace symlinks."""
        repo_root = temp_project / "apm_modules" / "owner" / "repo"
        repo_root.mkdir(parents=True)
        outside = temp_project / "outside" / "dep-hooks"
        outside.mkdir(parents=True)
        (outside / "SKILL.md").write_text("# External Skill\n", encoding="utf-8")
        try:
            (repo_root / "collections").symlink_to(outside.parent, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"symlink unavailable: {exc}")

        assert dependency_hook_sources(temp_project) == set()

    def test_bounded_dependency_scan_rejects_symlinked_marker(
        self,
        temp_project: Path,
    ) -> None:
        """Fallback discovery does not accept symlinked package markers."""
        package_root = temp_project / "apm_modules" / "owner" / "repo" / "collections" / "dep-hooks"
        package_root.mkdir(parents=True)
        outside_hooks = temp_project / "outside" / "hooks"
        outside_hooks.mkdir(parents=True)
        try:
            (package_root / "hooks").symlink_to(outside_hooks, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"symlink unavailable: {exc}")

        assert dependency_hook_sources(temp_project) == set()

    def test_root_local_source_marker_does_not_collide_with_dependency_name(
        self,
        temp_project: Path,
    ) -> None:
        """Root source markers are namespaced even when apm.yml matches a dependency."""
        hook_data = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo shared"}],
                    }
                ]
            }
        }
        root_info = self._make_root_local_pkg(
            temp_project,
            manifest_name="matching-dep",
            hook_data=hook_data,
        )
        dep_info = self._make_pkg(temp_project, "matching-dep", {"hooks.json": hook_data})

        integrator = HookIntegrator()
        integrator.integrate_package_hooks_claude(dep_info, temp_project)
        integrator.integrate_package_hooks_claude(root_info, temp_project)

        sources = self._claude_sources(temp_project, "PreToolUse")
        assert sources == ["_local/matching-dep", "matching-dep"]  # canonical order (#5285)

    def test_root_local_heals_stale_source_for_multiple_hook_files_same_event(
        self,
        temp_project: Path,
    ) -> None:
        """Stale-source healing applies to every root hook file for an event."""
        first = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo first"}],
                    }
                ]
            }
        }
        second = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo second"}],
                    }
                ]
            }
        }
        root_info = self._make_root_local_pkg(
            temp_project,
            manifest_name="sample-project",
            hook_data=first,
        )
        (temp_project / ".apm" / "hooks" / "z-second.json").write_text(
            json.dumps(second),
            encoding="utf-8",
        )
        settings_path = temp_project / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "echo second"}],
                                "_apm_source": "old-root-name",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        HookIntegrator().integrate_package_hooks_claude(root_info, temp_project)

        entries = self._read_claude_settings(temp_project)["hooks"]["PreToolUse"]
        commands = [e["hooks"][0]["command"] for e in entries if isinstance(e, dict)]
        sources = self._claude_sources(temp_project, "PreToolUse")
        assert commands == ["echo first", "echo second"]
        assert sources == ["_local/sample-project", "_local/sample-project"]

    def test_reinstall_clears_aliased_events(self, temp_project: Path) -> None:
        """Re-integration removes stale postToolUse (camelCase) aliases.

        Simulates a corrupted pre-fix state where the same package has entries
        under both PostToolUse and postToolUse, then verifies that after a
        fresh install only the PascalCase key survives.
        """
        # Simulate corrupted pre-fix state
        claude_dir = temp_project / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        corrupted = {
            "hooks": {
                "PostToolUse": [
                    {"type": "command", "command": "echo stale", "_apm_source": "alias-pkg"}
                ],
                "postToolUse": [
                    {"type": "command", "command": "echo stale-alias", "_apm_source": "alias-pkg"}
                ],
            }
        }
        (claude_dir / "settings.json").write_text(json.dumps(corrupted, indent=2), encoding="utf-8")

        pkg_info = self._make_pkg(
            temp_project,
            "alias-pkg",
            {
                "hooks.json": {
                    "hooks": {"PostToolUse": [{"type": "command", "command": "echo fresh"}]}
                }
            },
        )

        HookIntegrator().integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        assert "postToolUse" not in hooks, (
            "Stale camelCase alias key must be removed after reinstall"
        )
        assert "PostToolUse" in hooks, "PascalCase key must remain after reinstall"
        # Ensure the stale alias entry is gone -- only the fresh entry survives
        commands = [e.get("command", "") for e in hooks["PostToolUse"] if isinstance(e, dict)]
        assert all("stale" not in cmd for cmd in commands), (
            f"Stale alias entries must be cleared; found: {commands}"
        )

    # ------------------------------------------------------------------
    # Group E: Regression
    # ------------------------------------------------------------------

    def test_reinstall_still_idempotent_with_alias_events(self, temp_project: Path) -> None:
        """Running Claude integration 3 times with alias events must not grow entries."""
        pkg_info = self._make_pkg(
            temp_project,
            "idempotent-pkg",
            {
                "hooks.json": {
                    "hooks": {"PostToolUse": [{"type": "command", "command": "echo idempotent"}]}
                },
                "more-hooks.json": {
                    "hooks": {"postToolUse": [{"type": "command", "command": "echo idempotent"}]}
                },
            },
        )

        integrator = HookIntegrator()
        for _ in range(3):
            integrator.integrate_package_hooks_claude(pkg_info, temp_project)

        hooks = self._read_claude_settings(temp_project).get("hooks", {})
        entries = hooks.get("PostToolUse", [])
        assert len(entries) == 1, (
            f"Entry count must remain constant across re-installs; got {len(entries)}"
        )


# ==================================================================
# Windsurf hook path rewriting
# ==================================================================


class TestWindsurfHookPathRewriting:
    """Tests for windsurf target branch in _rewrite_command_for_target."""

    def test_rewrite_plugin_root_for_windsurf(self, tmp_path: Path) -> None:
        """${CLAUDE_PLUGIN_ROOT}/scripts/foo.sh rewrites to .windsurf/hooks/<pkg>/..."""
        pkg_dir = tmp_path / "pkg"
        scripts_dir = pkg_dir / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "foo.sh").write_bytes(b"#!/bin/bash\necho hello")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "bash ${CLAUDE_PLUGIN_ROOT}/scripts/foo.sh",
            pkg_dir,
            "my-hooks",
            "windsurf",
        )

        assert "${CLAUDE_PLUGIN_ROOT}" not in cmd
        expected_rel = ".windsurf/hooks/my-hooks/scripts/foo.sh"
        assert expected_rel in cmd
        assert len(scripts) == 1
        assert scripts[0][1] == expected_rel

    def test_rewrite_relative_path_for_windsurf(self, tmp_path: Path) -> None:
        """./scripts/bar.sh rewrites to .windsurf/hooks/<pkg>/..."""
        pkg_dir = tmp_path / "pkg"
        scripts_dir = pkg_dir / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "bar.sh").write_bytes(b"#!/bin/bash\necho bar")

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "./scripts/bar.sh",
            pkg_dir,
            "test-pkg",
            "windsurf",
        )

        assert "./" not in cmd
        expected_rel = ".windsurf/hooks/test-pkg/scripts/bar.sh"
        assert expected_rel in cmd
        assert len(scripts) == 1

    def test_system_command_unchanged_for_windsurf(self, tmp_path: Path) -> None:
        """System commands pass through unmodified for windsurf target."""
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True)

        integrator = HookIntegrator()
        cmd, scripts = integrator._rewrite_command_for_target(
            "npx prettier --check .",
            pkg_dir,
            "my-pkg",
            "windsurf",
        )

        assert cmd == "npx prettier --check ."
        assert len(scripts) == 0


class TestWindsurfPathTraversalGuard:
    """Regression: ensure_path_within guard on script copy prevents traversal.

    This test targets the ``ensure_path_within(target_script, project_root)``
    guard that the security specialist is adding around the ``shutil.copy2``
    calls in ``integrate_package_hooks`` / ``_integrate_merged_hooks``.
    """

    def test_copy_rejects_traversal_target_rel(self, tmp_path: Path) -> None:
        """PathTraversalError raised when target_rel escapes project root."""
        from apm_cli.utils.path_security import PathTraversalError

        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".windsurf").mkdir()

        pkg_dir = tmp_path / "pkg"
        scripts_dir = pkg_dir / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "evil.sh").write_bytes(b"#!/bin/bash\necho pwned")

        # The rewrite stage already filters traversal (defence layer 1).
        # ensure_path_within is defence-in-depth (layer 2) on the copy loop.
        # We directly test that ensure_path_within rejects traversal.
        with pytest.raises(PathTraversalError):
            from apm_cli.utils.path_security import ensure_path_within

            target_script = project_root / ".." / ".." / "etc" / "passwd"
            ensure_path_within(target_script, project_root)


class TestHookScriptAdopt:
    """Regression: hook integrator silently adopts byte-identical pre-existing scripts.

    Same catch-22 the non-skill integrators close: when ``apm.lock.yaml`` lost
    ``deployed_files`` for a hook package and the referenced scripts are still
    on disk byte-identical to source, the install must adopt them (append to
    ``target_paths`` so they re-enter ``deployed_files``) instead of treating
    them as user-authored collisions and skipping. Otherwise the next install
    with ``required-packages-deployed`` enforced is permanently blocked.
    """

    @pytest.fixture
    def temp_project(self):
        temp_dir = tempfile.mkdtemp()
        project = Path(temp_dir)
        (project / ".github").mkdir()
        yield project
        shutil.rmtree(temp_dir, ignore_errors=True)

    def _setup_hookify_with_preexisting_scripts(self, project: Path) -> PackageInfo:
        """Hookify package + pre-place all scripts at their target paths byte-identical."""
        pkg_dir = project / "apm_modules" / "anthropics" / "hookify"
        hooks_dir = pkg_dir / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "hooks.json").write_text(json.dumps(HOOKIFY_HOOKS_JSON, indent=2))
        scripts_dir_target = project / ".github" / "hooks" / "scripts" / "hookify" / "hooks"
        scripts_dir_target.mkdir(parents=True, exist_ok=True)
        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            content = f"#!/usr/bin/env python3\n# {script}"
            (hooks_dir / script).write_text(content)
            (scripts_dir_target / script).write_text(content)
        return _make_package_info(pkg_dir, "hookify")

    def test_vscode_adopts_byte_identical_scripts_with_no_managed_files(self, temp_project):
        """managed_files=None + on-disk scripts byte-identical to source -> silent adopt."""
        pkg_info = self._setup_hookify_with_preexisting_scripts(temp_project)
        integrator = HookIntegrator()

        result = integrator.integrate_package_hooks(pkg_info, temp_project, managed_files=None)

        # All four scripts must land in target_paths so deployed_files
        # repopulates and the catch-22 self-heals.
        scripts_dir = temp_project / ".github" / "hooks" / "scripts" / "hookify" / "hooks"
        for script in ["pretooluse.py", "posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            assert (scripts_dir / script) in result.target_paths, (
                f"{script} missing from target_paths -- catch-22 reproduces for hook scripts"
            )

    def test_vscode_does_not_adopt_modified_scripts(self, temp_project):
        """Pre-existing script with DIFFERENT content -> still treated as user-authored."""
        pkg_info = self._setup_hookify_with_preexisting_scripts(temp_project)
        # Mutate one target script so it diverges from source.
        scripts_dir_target = temp_project / ".github" / "hooks" / "scripts" / "hookify" / "hooks"
        (scripts_dir_target / "pretooluse.py").write_text("#!/usr/bin/env python3\n# user edited")

        integrator = HookIntegrator()
        result = integrator.integrate_package_hooks(pkg_info, temp_project, managed_files=None)

        # Adopt fires for the three identical scripts; the modified one is skipped.
        for script in ["posttooluse.py", "stop.py", "userpromptsubmit.py"]:
            assert (scripts_dir_target / script) in result.target_paths
        assert (scripts_dir_target / "pretooluse.py") not in result.target_paths


@pytest.mark.parametrize("spec", ["local-bundle/x", "gitlab.com/local-bundle/x"])
def test_dependency_named_local_bundle_stays_dependency_owned(spec: str) -> None:
    """A dependency cannot claim the local-bundle hook marker namespace (#3700)."""
    from apm_cli.integration.hook_ownership import (
        dependency_hook_source_marker,
        drop_dependency_owned_entries,
        is_local_bundle_hook_source,
        local_bundle_hook_source_marker,
    )
    from apm_cli.models.dependency.reference import DependencyReference

    marker = dependency_hook_source_marker(DependencyReference.parse(spec))
    bundle_marker = local_bundle_hook_source_marker("x")
    assert not is_local_bundle_hook_source(marker)
    hooks = {"PreToolUse": [{"_apm_source": marker}, {"_apm_source": bundle_marker}]}
    assert drop_dependency_owned_entries(hooks)
    assert hooks == {"PreToolUse": [{"_apm_source": bundle_marker}]}


# --- Empty hook source leaves the target config file alone (#7190) ---


@pytest.mark.parametrize("target_name", ["claude", "cursor", "codex", "gemini", "antigravity"])
def test_empty_hook_document_writes_no_target_config(tmp_path, target_name):
    """A package whose hook file contributes zero entries creates no config file (#7190)."""
    project = tmp_path / "project"
    target = KNOWN_TARGETS[target_name]
    (project / target.root_dir).mkdir(parents=True)
    pkg_dir = tmp_path / "pkg"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))

    result = HookIntegrator().integrate_hooks_for_target(
        target, _make_package_info(pkg_dir, "empty-hooks"), project
    )

    config_path = project / target.root_dir / native_hook_config(target_name).config_filename
    assert not config_path.exists()
    assert result.files_integrated == 0
    assert result.hooks_registered == 0
    # No sidecar appears either: nothing was owned.
    assert not (config_path.parent / _APM_HOOKS_SIDECAR).exists()


@pytest.mark.parametrize("target_name", ["claude", "cursor", "antigravity"])
def test_empty_hook_document_keeps_existing_config_bytes(tmp_path, target_name):
    """An existing target config stays byte-identical when the package contributes no entries (#7190)."""
    project = tmp_path / "project"
    target = KNOWN_TARGETS[target_name]
    (project / target.root_dir).mkdir(parents=True)
    pkg_dir = tmp_path / "pkg"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))
    config_path = project / target.root_dir / native_hook_config(target_name).config_filename
    existing_by_target = {
        "claude": {"permissions": {"allow": ["Bash"]}},
        "cursor": {"version": 1, "hooks": {"stop": [{"command": "echo user"}]}},
        "antigravity": {"mine": {"Stop": []}},
    }
    existing = existing_by_target[target_name]
    config_path.write_text(json.dumps(existing, indent=3))
    before = config_path.read_bytes()

    HookIntegrator().integrate_hooks_for_target(
        target, _make_package_info(pkg_dir, "empty-hooks"), project
    )

    assert config_path.read_bytes() == before


def test_empty_hook_document_still_retires_previously_owned_entries(tmp_path):
    """A package that owned entries before keeps the normal write path when its hook file is now empty (#7190)."""
    project = tmp_path / "project"
    claude = project / ".claude"
    claude.mkdir(parents=True)
    settings = claude / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "_apm_source": "empty-hooks",
                            "hooks": [{"type": "command", "command": "echo old"}],
                        }
                    ]
                }
            }
        )
    )
    pkg_dir = tmp_path / "empty-hooks"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"], _make_package_info(pkg_dir, "empty-hooks"), project
    )

    assert json.loads(settings.read_text()) == {"hooks": {}}


def test_empty_hook_document_leaves_sibling_sidecar_and_user_formatted_config_alone(tmp_path):
    """A shared sidecar owned by a sibling package does not force a rewrite (#7190, #7195)."""
    project = tmp_path / "project"
    claude = project / ".claude"
    claude.mkdir(parents=True)
    sibling = tmp_path / "sibling-pkg"
    (sibling / "hooks").mkdir(parents=True)
    (sibling / "hooks" / "hooks.json").write_text(
        json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo sibling"}]}]}}
        )
    )
    empty = tmp_path / "empty-hooks"
    (empty / "hooks").mkdir(parents=True)
    (empty / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))
    integrator = HookIntegrator()
    integrator.integrate_hooks_for_target(
        KNOWN_TARGETS["claude"], _make_package_info(sibling, "sibling-pkg"), project
    )
    settings = claude / "settings.json"
    sidecar = claude / _APM_HOOKS_SIDECAR
    assert sidecar.exists()
    data = json.loads(settings.read_text())
    data["permissions"] = {"allow": ["Bash"]}
    settings.write_text(json.dumps(data, indent=4))
    before_settings = settings.read_bytes()
    before_sidecar = sidecar.read_bytes()

    result = integrator.integrate_hooks_for_target(
        KNOWN_TARGETS["claude"], _make_package_info(empty, "empty-hooks"), project
    )

    assert settings.read_bytes() == before_settings
    assert sidecar.read_bytes() == before_sidecar
    assert result.files_integrated == 0


def test_hook_write_helpers_distinguish_empty_ownership():
    """The suppression helper keys on the Counter element, not the always-truthy tuple (#7190)."""
    empty = (Counter(), frozenset())
    owned = (Counter({("Stop", ""): 1}), frozenset())
    markers = frozenset({"empty-hooks"})

    assert empty_hook_write_suppressed(0, empty, {}, markers)
    assert not empty_hook_write_suppressed(1, empty, {}, markers)
    assert not empty_hook_write_suppressed(0, owned, {}, markers)
    # Only this package's sidecar claims keep the cleanup write path.
    own_claim = {"Stop": [{"_apm_source": "empty-hooks"}]}
    sibling_claim = {"Stop": [{"_apm_source": "sibling-pkg"}]}
    assert not empty_hook_write_suppressed(0, empty, own_claim, markers)
    assert empty_hook_write_suppressed(0, empty, sibling_claim, markers)
    assert sidecar_claims_for(own_claim, markers)
    assert not sidecar_claims_for(sibling_claim, markers)
    assert not sidecar_claims_for({}, markers)
    # Non-text markers in a malformed shared sidecar are never APM's claims.
    malformed = {"Stop": [{"_apm_source": []}, {"_apm_source": {"marker": "x"}}]}
    assert not sidecar_claims_for(malformed, markers)
    assert empty_hook_write_suppressed(0, empty, malformed, markers)
    log = MagicMock()
    target: dict = {}
    assert inject_defaults(target, "hooks.json", {"version": 1}, log) == ["version"]
    assert target == {"version": 1}
    log.debug.reset_mock()
    assert inject_defaults({"version": 2}, "hooks.json", {"version": 1}, log) == []
    log.debug.assert_not_called()


def test_unsupported_hook_event_still_reports_copied_scripts(tmp_path):
    """A suppressed settings write keeps the copied script results and paths (#7190, #7195)."""
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    pkg_dir = tmp_path / "unsupported-hooks"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks-handlers").mkdir(parents=True)
    (pkg_dir / "hooks-handlers" / "run.sh").write_text("#!/bin/bash\nexit 0")
    (pkg_dir / "hooks" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UnsupportedEvent": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "${CLAUDE_PLUGIN_ROOT}/hooks-handlers/run.sh",
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )

    result = HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"], _make_package_info(pkg_dir, "unsupported-hooks"), project
    )

    assert not (project / ".claude" / "settings.json").exists()
    assert result.files_integrated == 0
    assert result.scripts_copied == 1
    assert result.target_paths


def test_empty_hook_document_keeps_antigravity_reserved_container_byte_identical(tmp_path):
    """An empty reserved container already on disk stays byte-identical (#7190, #5551)."""
    project = tmp_path / "project"
    agents = project / ".agents"
    agents.mkdir(parents=True)
    hooks_json = agents / "hooks.json"
    hooks_json.write_text(json.dumps({"apm": {}, "mine": {"Stop": []}}, indent=4))
    before = hooks_json.read_bytes()
    pkg_dir = tmp_path / "empty-hooks"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"], _make_package_info(pkg_dir, "empty-hooks"), project
    )

    assert hooks_json.read_bytes() == before


def test_empty_hook_document_still_removes_a_stale_sidecar(tmp_path):
    """A stale ownership sidecar is still cleaned when no entries were contributed (#7190)."""
    project = tmp_path / "project"
    claude = project / ".claude"
    claude.mkdir(parents=True)
    sidecar = claude / _APM_HOOKS_SIDECAR
    sidecar.write_text(json.dumps({"Stop": [{"_apm_source": "empty-hooks"}]}))
    pkg_dir = tmp_path / "empty-hooks"
    (pkg_dir / "hooks").mkdir(parents=True)
    (pkg_dir / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {}}))

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"], _make_package_info(pkg_dir, "empty-hooks"), project
    )

    assert not sidecar.exists()
