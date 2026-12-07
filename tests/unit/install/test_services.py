"""Unit tests for apm_cli.install.services (_deployed_path_entry and Amendment 6 warning)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict  # noqa: F401, UP035
from unittest.mock import MagicMock, call, patch  # noqa: F401

import pytest

from apm_cli.install.deployed_paths import skill_bundle_file_entries
from apm_cli.install.services import (
    IntegratorBundle,
    _deployed_path_entry,
    _plugin_bin_deployable,
)
from apm_cli.integration.targets import KNOWN_TARGETS, target_supports_primitive
from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map
from apm_cli.utils.paths import portable_relpath
from tests.utils.config_cache import config_cache_for

# ---------------------------------------------------------------------------
# Helper: convert legacy integrators dict to IntegratorBundle
# ---------------------------------------------------------------------------


def _to_bundle(d: dict) -> IntegratorBundle:
    return IntegratorBundle(
        prompt=d["prompt_integrator"],
        agent=d["agent_integrator"],
        skill=d["skill_integrator"],
        instruction=d["instruction_integrator"],
        command=d["command_integrator"],
        hook=d["hook_integrator"],
    )


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_config_cache():
    """Reset the in-process config cache before and after every test."""
    from apm_cli.config import _invalidate_config_cache

    _invalidate_config_cache()
    yield
    _invalidate_config_cache()


@pytest.fixture
def inject_config(monkeypatch: pytest.MonkeyPatch):
    """Directly inject a dict into the config cache -- no disk I/O."""
    import apm_cli.config as _conf

    def _set(cfg: dict[str, Any]) -> None:
        monkeypatch.setattr(_conf, "_config_cache", config_cache_for(cfg))

    return _set


def _make_cowork_target(cowork_root: Path) -> Any:
    """Return a TargetProfile with resolved_deploy_root set for cowork.

    Args:
        cowork_root: The resolved cowork skills root directory.

    Returns:
        A frozen TargetProfile suitable for cowork tests.
    """
    return replace(KNOWN_TARGETS["copilot-cowork"], resolved_deploy_root=cowork_root)


def _make_copilot_app_target(app_root: Path) -> Any:
    """Return a TargetProfile with resolved_deploy_root set for copilot-app."""
    return replace(KNOWN_TARGETS["copilot-app"], resolved_deploy_root=app_root)


def test_plugin_bin_plan_includes_only_deployable_plugin_content(tmp_path: Path) -> None:
    """Only plugin bins that can reach Claude are admitted to the source plan."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.models.apm_package import PackageType

    package_root = tmp_path / "plugin"
    (package_root / "bin").mkdir(parents=True)
    package = SimpleNamespace(
        package_type=PackageType.MARKETPLACE_PLUGIN,
        install_path=package_root,
        get_canonical_dependency_string=lambda: "owner/plugin",
    )
    claude = SimpleNamespace(
        name="claude",
        auto_create=True,
        supports=lambda primitive: primitive == "skills",
    )

    assert _plugin_bin_deployable(
        package,
        [claude],
        project_root=tmp_path,
        scope=InstallScope.USER,
        policy=None,
        skip_bin=False,
    )
    assert not _plugin_bin_deployable(
        package,
        [claude],
        project_root=tmp_path,
        scope=InstallScope.PROJECT,
        policy=None,
        skip_bin=False,
    )


# ---------------------------------------------------------------------------
# IntegratorBundle frozen contract
# ---------------------------------------------------------------------------


class TestIntegratorBundleFrozen:
    """IntegratorBundle must be immutable (frozen=True contract)."""

    def test_cannot_mutate_field(self) -> None:
        from dataclasses import FrozenInstanceError
        from unittest.mock import MagicMock

        bundle = IntegratorBundle(
            prompt=MagicMock(),
            agent=MagicMock(),
            skill=MagicMock(),
            instruction=MagicMock(),
            command=MagicMock(),
            hook=MagicMock(),
        )
        with pytest.raises(FrozenInstanceError):
            bundle.prompt = MagicMock()  # type: ignore[misc]


# ---------------------------------------------------------------------------
# TestDeployedPathEntry
# ---------------------------------------------------------------------------


class TestDeployedPathEntry:
    """Tests for _deployed_path_entry lockfile path generation."""

    def test_relative_path_for_project_target(self, tmp_path: Path) -> None:
        project_root = tmp_path / "project"
        project_root.mkdir()
        target_path = project_root / ".github" / "skills" / "foo" / "SKILL.md"
        result = _deployed_path_entry(target_path, project_root, targets=[])
        assert result == ".github/skills/foo/SKILL.md"

    def test_cowork_uri_for_out_of_tree_path(self, tmp_path: Path) -> None:
        cowork_root = tmp_path / "cowork-skills"
        cowork_root.mkdir()
        project_root = tmp_path / "project"
        project_root.mkdir()
        target_path = cowork_root / "my-skill" / "SKILL.md"
        cowork_target = _make_cowork_target(cowork_root)

        with patch(
            "apm_cli.integration.copilot_cowork_paths.to_lockfile_path",
            return_value="cowork://skills/my-skill/SKILL.md",
        ):
            result = _deployed_path_entry(target_path, project_root, targets=[cowork_target])
        assert result == "cowork://skills/my-skill/SKILL.md"

    def test_copilot_app_uri_for_out_of_tree_synthetic_path(self, tmp_path: Path) -> None:
        """copilot-app synthesises ``<root>/workflows/<id>`` paths that
        live outside the project tree; ``_deployed_path_entry`` must
        encode them as ``copilot-app-db://workflows/<id>`` so the
        lockfile pipeline does not try to make them project-relative."""
        app_root = tmp_path / "copilot-data"
        app_root.mkdir()
        project_root = tmp_path / "project"
        project_root.mkdir()
        wf_id = "apm--acme-org--demo-pkg--daily-digest"
        target_path = app_root / "workflows" / wf_id
        app_target = _make_copilot_app_target(app_root)

        result = _deployed_path_entry(target_path, project_root, targets=[app_target])

        assert result == f"copilot-app-db://workflows/{wf_id}"

        # Round-trip: the URI must decode back to the original id.
        from apm_cli.integration.copilot_app_db import from_lockfile_uri

        assert from_lockfile_uri(result) == wf_id

    def test_runtime_error_when_no_matching_target(self, tmp_path: Path) -> None:
        """Out-of-tree path with no dynamic-root target must raise, not silently store an absolute path."""
        project_root = tmp_path / "project"
        project_root.mkdir()
        target_path = tmp_path / "outside" / "file.md"
        with pytest.raises(RuntimeError, match="This is a bug"):
            _deployed_path_entry(target_path, project_root, targets=[])

    def test_absolute_static_root_rejects_symlink_escape(self, tmp_path: Path) -> None:
        from apm_cli.utils.path_security import PathTraversalError

        project_root = tmp_path / "home"
        project_root.mkdir()
        config_root = tmp_path / "claude-config"
        config_root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (config_root / "rules").symlink_to(outside, target_is_directory=True)
        target_path = config_root / "rules" / "managed.md"
        target_path.write_text("managed\n", encoding="utf-8")
        claude_target = replace(KNOWN_TARGETS["claude"], root_dir=str(config_root))

        with pytest.raises(PathTraversalError):
            _deployed_path_entry(target_path, project_root, targets=[claude_target])

    def test_absolute_static_root_returns_portable_relpath(self, tmp_path: Path) -> None:
        project_root = tmp_path / "home"
        project_root.mkdir()
        config_root = tmp_path / "claude-config"
        target_path = config_root / "rules" / "managed.md"
        target_path.parent.mkdir(parents=True)
        target_path.write_text("managed\n", encoding="utf-8")
        claude_target = replace(KNOWN_TARGETS["claude"], root_dir=str(config_root))

        result = _deployed_path_entry(target_path, project_root, targets=[claude_target])

        assert result == portable_relpath(target_path, project_root)

    def test_path_traversal_error_propagates_from_cowork_translation(self, tmp_path: Path) -> None:
        """PathTraversalError from to_lockfile_path must propagate, never be swallowed."""
        from apm_cli.utils.path_security import PathTraversalError

        cowork_root = tmp_path / "cowork-skills"
        cowork_root.mkdir()
        project_root = tmp_path / "project"
        project_root.mkdir()
        # target_path is deliberately outside the cowork_root
        target_path = tmp_path / "evil" / "escape.md"
        cowork_target = _make_cowork_target(cowork_root)

        with pytest.raises(PathTraversalError):
            _deployed_path_entry(target_path, project_root, targets=[cowork_target])

    @pytest.mark.parametrize(
        "dir_prefix",
        [".github", ".claude", ".cursor", ".codex"],
    )
    def test_deployed_path_entry_non_cowork_lockfile_unchanged_parametrised(
        self, dir_prefix: str, tmp_path: Path
    ) -> None:
        project_root = tmp_path / "project"
        project_root.mkdir()
        target_path = project_root / dir_prefix / "sub" / "file.md"
        result = _deployed_path_entry(target_path, project_root, targets=[])
        expected = f"{dir_prefix}/sub/file.md"
        assert result == expected


@pytest.mark.windows_compat
def test_skill_bundle_file_entries_omit_python_compiled_artifacts(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    skill_dir = project_root / ".agents" / "skills" / "example"
    scripts = skill_dir / "scripts"
    cache = scripts / "__pycache__"
    cache.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Example\n", encoding="utf-8")
    (scripts / "helper.py").write_text("print('ok')\n", encoding="utf-8")
    (scripts / "helper.pyc").write_bytes(b"legacy-bytecode")
    (cache / "helper.cpython-312.pyc").write_bytes(b"cached-bytecode")

    entries = skill_bundle_file_entries(skill_dir, project_root, targets=[])

    assert sorted(entries) == [
        ".agents/skills/example/SKILL.md",
        ".agents/skills/example/scripts/helper.py",
    ]


# ---------------------------------------------------------------------------
# TestAmendment6Warning
# ---------------------------------------------------------------------------


class TestAmendment6Warning:
    """Tests for the cowork non-skill primitive warning in integrate_package_primitives."""

    def _make_ctx(self, cowork_active: bool = True) -> MagicMock:
        """Build a minimal ctx mock for Amendment 6 testing.

        Args:
            cowork_active: Whether cowork_nonsupported_warned starts False.

        Returns:
            A MagicMock configured as an InstallContext.
        """
        ctx = MagicMock()
        ctx.cowork_nonsupported_warned = False
        ctx.unsupported_warned_targets = set()
        return ctx

    def _make_pkg_info(self, tmp_path: Path, non_skill_dirs: list[str] | None = None) -> MagicMock:
        """Create a package info mock with optional non-skill directories.

        Args:
            tmp_path: Base temp directory.
            non_skill_dirs: Subdirectory names under .apm/ to create.

        Returns:
            A MagicMock configured as PackageInfo.
        """
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        apm_dir = pkg_dir / ".apm"
        apm_dir.mkdir(exist_ok=True)
        if non_skill_dirs:
            for d in non_skill_dirs:
                sub = apm_dir / d
                sub.mkdir(exist_ok=True)
                (sub / "placeholder.md").write_text("# content")
        pkg = MagicMock()
        pkg.install_path = pkg_dir
        pkg.name = "test-pkg"
        return pkg

    def test_warning_fires_once_per_run_with_non_skill_primitives(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        copilot = KNOWN_TARGETS["copilot"]
        targets = [copilot, cowork_target]

        pkg_info = self._make_pkg_info(tmp_path, ["agents"])
        logger = MagicMock()
        diagnostics = MagicMock()
        ctx = self._make_ctx()

        # Mock all integrators to avoid real dispatch
        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        # Make skill_integrator.integrate_package_skill return a result
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        # Mock dispatch table to skip integration loops
        mock_dispatch = {}
        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value=mock_dispatch,
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                package_name="test-pkg",
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )

        # Warning should have fired
        warning_calls = [c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(warning_calls) == 1
        assert ctx.cowork_nonsupported_warned is True

        # Second call should NOT fire again
        pkg_info2 = self._make_pkg_info(tmp_path / "pkg2", ["prompts"])
        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value=mock_dispatch,
        ):
            integrate_package_primitives(
                pkg_info2,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                package_name="test-pkg2",
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )
        warning_calls_after = [
            c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()
        ]
        assert len(warning_calls_after) == 1  # still just 1

    def test_warning_does_not_fire_when_only_skills(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        targets = [cowork_target]

        # Package has only skills dir (no non-skill dirs)
        pkg_info = self._make_pkg_info(tmp_path, ["skills"])
        logger = MagicMock()
        diagnostics = MagicMock()
        ctx = self._make_ctx()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )
        warning_calls = [c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(warning_calls) == 0

    def test_warning_does_not_fire_when_cowork_not_active(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({})
        from apm_cli.install.services import integrate_package_primitives

        copilot = KNOWN_TARGETS["copilot"]
        targets = [copilot]

        pkg_info = self._make_pkg_info(tmp_path, ["agents"])
        logger = MagicMock()
        diagnostics = MagicMock()
        ctx = self._make_ctx()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )
        warning_calls = [c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(warning_calls) == 0

    def test_warning_does_not_fire_when_ctx_is_none(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        targets = [cowork_target]

        pkg_info = self._make_pkg_info(tmp_path, ["agents"])
        logger = MagicMock()
        diagnostics = MagicMock()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        # ctx=None should not raise
        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                logger=logger,
                ctx=None,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )
        # No exception is the assertion

    def test_warning_msg_text_includes_package_name_and_primitive_types(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        targets = [cowork_target]

        pkg_info = self._make_pkg_info(tmp_path, ["agents"])
        logger = MagicMock()
        diagnostics = MagicMock()
        ctx = self._make_ctx()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                package_name="my-awesome-pkg",
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )
        warning_calls = [c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(warning_calls) == 1
        msg = str(warning_calls[0])
        assert "my-awesome-pkg" in msg
        assert "agents" in msg

    def test_warning_goes_to_diagnostics_only(self, tmp_path: Path, inject_config: Any) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        targets = [cowork_target]

        pkg_info = self._make_pkg_info(tmp_path, ["agents"])
        logger = MagicMock()
        ctx = self._make_ctx()
        diagnostics = MagicMock()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                package_name="diag-pkg",
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )

        # The install summary renders diagnostics; an inline line would repeat it.
        logger_warn_calls = [c for c in logger.warning.call_args_list if "cowork" in str(c).lower()]
        assert logger_warn_calls == []

        diagnostics.warn.assert_called_once()
        diag_msg = diagnostics.warn.call_args[0][0]
        assert "cowork" in diag_msg
        assert "diag-pkg" in diag_msg

    def test_warning_with_prompts_only_does_not_mention_commands(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        """Package with only prompts/ dir: warning says 'prompts', not 'commands'."""
        inject_config({"experimental": {"copilot_cowork": True}})
        from apm_cli.install.services import integrate_package_primitives

        cowork_target = _make_cowork_target(tmp_path / "cowork")
        targets = [cowork_target]

        # Package has only prompts dir (no agents, instructions, hooks, etc.)
        pkg_info = self._make_pkg_info(tmp_path, ["prompts"])
        logger = MagicMock()
        diagnostics = MagicMock()
        ctx = self._make_ctx()

        integrators = {
            k: MagicMock()
            for k in [
                "prompt_integrator",
                "agent_integrator",
                "skill_integrator",
                "instruction_integrator",
                "command_integrator",
                "hook_integrator",
            ]
        }
        skill_result = MagicMock()
        skill_result.target_paths = []
        skill_result.skill_created = False
        skill_result.sub_skills_promoted = 0
        skill_result.bin_deployed = 0
        integrators["skill_integrator"].integrate_package_skill.return_value = skill_result

        with patch(
            "apm_cli.integration.dispatch.get_dispatch_table",
            return_value={},
        ):
            integrate_package_primitives(
                pkg_info,
                tmp_path,
                skill_subset=None,
                targets=targets,
                diagnostics=diagnostics,
                package_name="prompts-only-pkg",
                logger=logger,
                ctx=ctx,
                integrators=_to_bundle(integrators),
                force=False,
                managed_files=None,
                allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
            )

        warning_calls = [c for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(warning_calls) == 1
        msg = str(warning_calls[0])
        assert "prompts" in msg
        assert "commands" not in msg


# Golden warning per target whose profile sets warn_unsupported_primitives, for a
# package shipping agents, prompts, instructions, hooks and skills. Pi lists only
# agents and hooks: its prompts deploy as commands and its instructions compile.
_UNSUPPORTED_PRIMITIVE_GOLDENS = {
    "copilot-cowork": (
        "copilot-cowork target does not support these primitives; "
        "pkg (agents, hooks, instructions, prompts) will not deploy them"
    ),
    "pi": "pi target does not support these primitives; pkg (agents, hooks) will not deploy them",
}


def test_unsupported_primitive_goldens_cover_every_flagged_target() -> None:
    flagged = {name for name, p in KNOWN_TARGETS.items() if p.warn_unsupported_primitives}
    assert flagged == set(_UNSUPPORTED_PRIMITIVE_GOLDENS)


@pytest.mark.parametrize("target_name", sorted(_UNSUPPORTED_PRIMITIVE_GOLDENS))
def test_unsupported_primitive_warning_golden_is_rendered_once(
    tmp_path: Path, target_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    apm_dir = tmp_path / ".apm"
    for sub in ("agents", "prompts", "instructions", "hooks", "skills"):
        (apm_dir / sub).mkdir(parents=True)
        (apm_dir / sub / "x.md").write_text("# x\n", encoding="utf-8")
    diagnostics = DiagnosticCollector()

    warn_unsupported_primitives(
        MagicMock(install_path=tmp_path),
        "pkg",
        [KNOWN_TARGETS[target_name]],
        MagicMock(cowork_nonsupported_warned=False),
        diagnostics,
    )
    diagnostics.render_summary()

    out = " ".join(capsys.readouterr().out.split())
    assert out.count(_UNSUPPORTED_PRIMITIVE_GOLDENS[target_name]) == 1, out


@pytest.mark.parametrize(
    "target_name",
    sorted(name for name, p in KNOWN_TARGETS.items() if p.warn_unsupported_primitives),
)
def test_the_warning_reads_only_directories_of_kinds_the_target_cannot_carry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
) -> None:
    """A kind the target carries is never read, so an unreadable one cannot fail install."""
    from pathlib import Path as _Path

    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    target = KNOWN_TARGETS[target_name]
    gaps = uncarried_primitives(target, PRIMITIVE_CARRIERS)
    apm_dir = tmp_path / ".apm"
    for kind in PRIMITIVE_CARRIERS:
        (apm_dir / kind).mkdir(parents=True)
        (apm_dir / kind / "x.md").write_text("# x\n", encoding="utf-8")
    read: list[str] = []
    real_iterdir = _Path.iterdir

    def recording_iterdir(self: _Path):
        read.append(self.name)
        return real_iterdir(self)

    monkeypatch.setattr(_Path, "iterdir", recording_iterdir)
    diagnostics = DiagnosticCollector()

    warn_unsupported_primitives(
        MagicMock(install_path=tmp_path),
        "pkg",
        [target],
        MagicMock(unsupported_warned_targets=set()),
        diagnostics,
    )

    assert sorted(read) == list(gaps), read
    assert len(diagnostics.by_category().get("warning", [])) == (1 if gaps else 0)


def test_one_target_warning_does_not_silence_another_target(tmp_path: Path) -> None:
    """Each flagged target warns for the first package it cannot fully deploy."""
    from apm_cli.install.context import InstallContext
    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    flagged = sorted(n for n, p in KNOWN_TARGETS.items() if p.warn_unsupported_primitives)
    targets = [KNOWN_TARGETS[name] for name in flagged]
    # Prompts reach targets that declare commands; agents reach none of them.
    prompt_gaps = [
        t.name
        for t in targets
        if not any(target_supports_primitive(t, c) for c in ("prompts", "commands"))
    ]
    command_carriers = [t.name for t in targets if t.name not in prompt_gaps]
    assert prompt_gaps and command_carriers, flagged
    ctx = InstallContext(
        project_root=tmp_path,
        apm_dir=tmp_path,
        apm_package=MagicMock(),
        existing_lockfile=None,
        logger=MagicMock(),
        diagnostics=MagicMock(),
    )
    diagnostics = DiagnosticCollector()
    for package, subdir in (("prompts-pkg", "prompts"), ("agents-pkg", "agents")):
        primitive_dir = tmp_path / package / ".apm" / subdir
        primitive_dir.mkdir(parents=True)
        (primitive_dir / "x.md").write_text("# x\n", encoding="utf-8")
        warn_unsupported_primitives(
            MagicMock(install_path=tmp_path / package), package, targets, ctx, diagnostics
        )

    messages = [d.message for d in diagnostics.by_category().get("warning", [])]
    for name in command_carriers:
        expected = f"{name} target does not support these primitives; agents-pkg (agents)"
        assert any(m.startswith(expected) for m in messages), messages
    assert len(messages) == len(flagged), messages
