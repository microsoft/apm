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
from apm_cli.integration.targets import KNOWN_TARGETS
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
        # Each kind under the file name its integrator discovers.
        names = {
            "agents": "placeholder.agent.md",
            "prompts": "placeholder.prompt.md",
            "instructions": "placeholder.instructions.md",
            "hooks": "placeholder.json",
        }
        if non_skill_dirs:
            for d in non_skill_dirs:
                sub = apm_dir / d
                sub.mkdir(exist_ok=True)
                (sub / names.get(d, "placeholder.md")).write_text("# content")
        pkg = MagicMock()
        pkg.install_path = pkg_dir
        pkg.name = "test-pkg"
        return pkg

    def test_warning_fires_once_per_target_and_package(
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

        def integrate(info: MagicMock, name: str) -> None:
            with patch(
                "apm_cli.integration.dispatch.get_dispatch_table",
                return_value=mock_dispatch,
            ):
                integrate_package_primitives(
                    info,
                    tmp_path,
                    skill_subset=None,
                    targets=targets,
                    diagnostics=diagnostics,
                    package_name=name,
                    logger=logger,
                    ctx=ctx,
                    integrators=_to_bundle(integrators),
                    force=False,
                    managed_files=None,
                    allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
                )

        # The same package again does not repeat the warning.
        integrate(pkg_info, "test-pkg")
        # Another package the target cannot fully deploy is reported too.
        integrate(self._make_pkg_info(tmp_path / "pkg2", ["prompts"]), "test-pkg2")
        messages = [str(c) for c in diagnostics.warn.call_args_list if "cowork" in str(c).lower()]
        assert len(messages) == 2, messages
        assert "test-pkg2 (prompts)" in messages[1]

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


# Golden warnings for a package shipping agents, prompts, instructions, hooks and
# skills. Pi lists only agents and hooks: its prompts deploy as commands and its
# instructions compile. Claude carries every kind and says nothing.
_UNSUPPORTED_PRIMITIVE_GOLDENS = {
    "claude": None,
    "copilot-cowork": (
        "copilot-cowork target does not support these primitives; "
        "pkg (agents, hooks, instructions, prompts) will not deploy them"
    ),
    "pi": "pi target does not support these primitives; pkg (agents, hooks) will not deploy them",
}
# Each kind under the file name its integrator discovers.
_KIND_SOURCES = {
    "agents": "x.agent.md",
    "prompts": "x.prompt.md",
    "instructions": "x.instructions.md",
    "hooks": "x.json",
    "skills": "x.md",
}


def _ship_every_kind(root: Path) -> None:
    for sub, name in _KIND_SOURCES.items():
        (root / ".apm" / sub).mkdir(parents=True)
        body = '{"hooks": {}}\n' if name.endswith(".json") else "# x\n"
        (root / ".apm" / sub / name).write_text(body, encoding="utf-8")


def _render_unsupported(
    package_root: Path, targets: list, capsys: pytest.CaptureFixture[str]
) -> list[str]:
    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    diagnostics = DiagnosticCollector()
    warn_unsupported_primitives(
        MagicMock(install_path=package_root),
        "pkg",
        targets,
        MagicMock(unsupported_warned_targets=set()),
        diagnostics,
    )
    diagnostics.render_summary()
    return capsys.readouterr().out.replace("\r\n", "\n").splitlines()


@pytest.mark.parametrize("target_name", sorted(_UNSUPPORTED_PRIMITIVE_GOLDENS))
def test_unsupported_primitive_warning_golden_is_rendered_once(
    tmp_path: Path, target_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.install.target_warnings import UNSUPPORTED_PRIMITIVES_WARNING

    _ship_every_kind(tmp_path)
    lines = _render_unsupported(tmp_path, [KNOWN_TARGETS[target_name]], capsys)

    golden = _UNSUPPORTED_PRIMITIVE_GOLDENS[target_name]
    if golden is None:
        stem = UNSUPPORTED_PRIMITIVES_WARNING.split("{target}")[1].split(";")[0]
        assert not any(stem in line for line in lines), lines
    else:
        assert lines.count(f"  [!] {golden}") == 1, lines


@pytest.mark.parametrize("scope", ["project", "user"])
def test_unsupported_primitive_warning_sees_root_agents_and_native_hooks(
    tmp_path: Path, scope: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The warning finds primitives where the integrators do: a root ``*.agent.md``
    and a Claude-native ``hooks/*.json``, not only ``.apm/<kind>/``."""
    (tmp_path / "reviewer.agent.md").write_text("---\nname: reviewer\n---\n\nReview.\n", "utf-8")
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "session.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    target = KNOWN_TARGETS["pi"].for_scope(user_scope=scope == "user")
    assert target is not None

    lines = _render_unsupported(tmp_path, [target], capsys)

    golden = "pi target does not support these primitives; pkg (agents, hooks) will not deploy them"
    assert lines.count(f"  [!] {golden}") == 1, lines


def test_windsurf_hooks_notice_is_one_line_per_install_naming_every_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6694 (QL): Windsurf no longer gets hooks; N hooked packages give ONE [!]
    naming them all, never one unsupported-primitives line per package (I9)."""
    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    diagnostics = DiagnosticCollector()
    ctx = MagicMock(unsupported_warned_targets=set())
    for name in ("alpha", "beta"):
        root = tmp_path / name
        (root / ".apm" / "hooks").mkdir(parents=True)
        (root / ".apm" / "hooks" / "h.json").write_text('{"hooks": {}}\n', encoding="utf-8")
        warn_unsupported_primitives(
            MagicMock(install_path=root), name, [KNOWN_TARGETS["windsurf"]], ctx, diagnostics
        )
    diagnostics.render_summary()
    lines = capsys.readouterr().out.replace("\r\n", "\n").splitlines()

    notices = [line for line in lines if line.startswith("  [!] ") and "windsurf" in line]
    assert notices == [
        "  [!] windsurf target never reads the hooks file APM wrote for it, "
        "so APM writes none; hooks from alpha, beta are not deployed"
    ], lines


def test_a_scope_without_hooks_is_not_reported_as_a_retired_hook_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6694: Antigravity carries hooks at project scope only; its user scope keeps
    the ordinary unsupported line and never claims APM wrote a hooks file there."""
    (tmp_path / ".apm" / "hooks").mkdir(parents=True)
    (tmp_path / ".apm" / "hooks" / "h.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    target = KNOWN_TARGETS["antigravity"].for_scope(user_scope=True)
    assert target is not None and "hooks" not in target.primitives

    lines = _render_unsupported(tmp_path, [target], capsys)

    golden = (
        "antigravity target does not support these primitives; pkg (hooks) will not deploy them"
    )
    assert lines.count(f"  [!] {golden}") == 1, lines
    assert not any("never reads the hooks file" in line for line in lines), lines


# The glob pattern each kind's integrator discovery reads.
_KIND_PATTERNS = {
    "*.agent.md": "agents",
    "**/*": "agents",
    "*.prompt.md": "prompts",
    "*.instructions.md": "instructions",
    "*.json": "hooks",
}


@pytest.mark.parametrize("target_name", sorted(KNOWN_TARGETS))
def test_the_warning_discovers_only_kinds_the_target_cannot_carry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
) -> None:
    """A kind the target carries is never discovered, so install pays nothing for it."""
    from pathlib import Path as _Path

    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.integration.hook_native_formats import retired_hook_target
    from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    target = KNOWN_TARGETS[target_name]
    gaps = uncarried_primitives(target, PRIMITIVE_CARRIERS)
    _ship_every_kind(tmp_path)
    read: set[str] = set()
    real_glob = _Path.glob

    def recording_glob(self: _Path, pattern: str, *args: Any, **kwargs: Any):
        read.add(_KIND_PATTERNS.get(pattern, pattern))
        return real_glob(self, pattern, *args, **kwargs)

    monkeypatch.setattr(_Path, "glob", recording_glob)
    diagnostics = DiagnosticCollector()

    warn_unsupported_primitives(
        MagicMock(install_path=tmp_path),
        "pkg",
        [target],
        MagicMock(unsupported_warned_targets=set()),
        diagnostics,
    )

    assert read == set(gaps), read
    # A retired hook target (#6694) names its hooks in the one grouped notice;
    # every other gap shares one unsupported-primitives line.
    retired = {"hooks"} & set(gaps) if retired_hook_target(target.name) else set()
    expected = int(bool(retired)) + int(bool(set(gaps) - retired))
    assert len(diagnostics.by_category().get("warning", [])) == expected


def test_each_target_warns_once_for_each_package_it_cannot_fully_deploy(tmp_path: Path) -> None:
    """No warning silences another target or another package; a repeat says nothing new."""
    from apm_cli.install.context import InstallContext
    from apm_cli.install.target_warnings import warn_unsupported_primitives
    from apm_cli.utils.diagnostics import DiagnosticCollector

    # copilot-cowork carries neither kind, codex lacks prompts, pi lacks agents.
    targets = [KNOWN_TARGETS[name] for name in ("codex", "copilot-cowork", "pi")]
    ctx = InstallContext(
        project_root=tmp_path,
        apm_dir=tmp_path,
        apm_package=MagicMock(),
        existing_lockfile=None,
        logger=MagicMock(),
        diagnostics=MagicMock(),
    )
    diagnostics = DiagnosticCollector()
    packages = (("prompts-pkg", "x.prompt.md"), ("agents-pkg", "x.agent.md"))
    for package, name in packages:
        (tmp_path / package).mkdir()
        (tmp_path / package / name).write_text("# x\n", encoding="utf-8")
    for package, _ in (*packages, packages[1]):
        warn_unsupported_primitives(
            MagicMock(install_path=tmp_path / package), package, targets, ctx, diagnostics
        )

    messages = sorted(d.message for d in diagnostics.by_category().get("warning", []))
    tail = "will not deploy them"
    assert messages == [
        f"codex target does not support these primitives; prompts-pkg (prompts) {tail}",
        f"copilot-cowork target does not support these primitives; agents-pkg (agents) {tail}",
        f"copilot-cowork target does not support these primitives; prompts-pkg (prompts) {tail}",
        f"pi target does not support these primitives; agents-pkg (agents) {tail}",
    ]
