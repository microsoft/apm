"""Tests for apm_cli.install.phases.targets (project-scope gate, auto-create)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field, replace  # noqa: F401
from pathlib import Path
from typing import Any, Dict, List, Optional  # noqa: F401, UP035
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.integration.copilot_cowork_paths import CoworkResolutionError
from apm_cli.integration.targets import KNOWN_TARGETS, TargetProfile
from tests.utils.config_cache import config_cache_for

pytestmark = pytest.mark.component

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


def _make_cowork_target(cowork_root: Path) -> TargetProfile:
    """Return a frozen TargetProfile with resolved_deploy_root for cowork.

    Args:
        cowork_root: The resolved cowork skills root directory.

    Returns:
        A frozen TargetProfile suitable for cowork tests.
    """
    return replace(KNOWN_TARGETS["copilot-cowork"], resolved_deploy_root=cowork_root)


def _make_ctx(
    tmp_path: Path,
    scope: InstallScope = InstallScope.PROJECT,
    target_override: str | None = None,
) -> MagicMock:
    """Build a minimal ctx mock for phase tests.

    Args:
        tmp_path: Base temp directory for project_root.
        scope: Install scope (PROJECT or USER).
        target_override: CLI --target value.

    Returns:
        A MagicMock configured as an InstallContext.
    """
    ctx = MagicMock()
    ctx.project_root = tmp_path / "project"
    ctx.project_root.mkdir(parents=True, exist_ok=True)
    ctx.scope = scope
    ctx.target_override = target_override
    ctx.target_decision = None
    ctx.apm_package = MagicMock()
    ctx.apm_package.target = None
    ctx.logger = MagicMock()
    ctx.targets = []
    ctx.integrators = {}
    ctx.legacy_skill_paths = False
    return ctx


def test_grok_cloud_disabled_flag_emits_enable_hint(
    tmp_path: Path,
    inject_config: Any,
) -> None:
    from apm_cli.install.phases.targets import _check_grok_cloud_flag_gate

    inject_config({"experimental": {"grok_cloud": False}})
    ctx = _make_ctx(tmp_path, target_override="grok-cloud")

    _check_grok_cloud_flag_gate("grok-cloud", [], ctx)

    from apm_cli.core.remediation import EXPERIMENTAL_FLAG_DISABLED

    ctx.logger.progress.assert_called_once_with(
        "The 'grok-cloud' target requires an experimental flag. "
        f"{EXPERIMENTAL_FLAG_DISABLED.bind(flag='grok-cloud').sentence()}",
        symbol="info",
    )


def test_plural_targets_without_singular_does_not_keep_legacy_copilot_fallback(
    tmp_path: Path,
) -> None:
    """targets: [claude] must not inherit legacy greenfield copilot fallback."""
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: demo\nversion: 0.1.0\ntargets:\n  - claude\n",
        encoding="utf-8",
    )
    ctx = _make_ctx(tmp_path)
    ctx.project_root = project
    ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")

    run(ctx)

    assert [target.name for target in ctx.targets] == ["claude"]
    assert (project / ".claude").is_dir()
    assert not (project / ".github").exists()


def test_run_conflicting_target_fields_exits_with_usage_code(tmp_path: Path) -> None:
    """target + targets conflicts must stay on the targets-phase error path.

    APMPackage.from_apm_yml raises ConflictingTargetsError at parse time for
    manifests with both target: and targets:. Use SimpleNamespace to bypass that
    and exercise the run() guard for packages entering via other construction routes.
    """
    from types import SimpleNamespace

    from apm_cli.install.phases.targets import run

    project = tmp_path / "project"
    project.mkdir()

    ctx = _make_ctx(tmp_path)
    ctx.project_root = project
    ctx.apm_package = SimpleNamespace(target="claude", targets=["copilot"])

    with pytest.raises(SystemExit) as exc_info:
        run(ctx)

    assert exc_info.value.code == 2
    ctx.logger.error.assert_called_once()


def test_config_default_target_used_when_cli_and_manifest_targets_absent(
    tmp_path: Path,
) -> None:
    """Uses config target as fallback when no --target or apm.yml target is set."""
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    ctx = _make_ctx(tmp_path)
    ctx.project_root = project
    ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")

    with patch("apm_cli.config.get_install_target", return_value="claude"):
        run(ctx)

    assert [target.name for target in ctx.targets] == ["claude"]
    assert (project / ".claude").is_dir()


def _clear_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's machine: no CI marker, whatever the runner exports (conftest
    drops only ``CI``; ``GITHUB_ACTIONS`` would switch on the team-only replay)."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for variable in CI_ENV_VARS:
        monkeypatch.delenv(variable, raising=False)


def _config_default_project(tmp_path: Path) -> Path:
    """A git checkout whose apm.yml declares the team target copilot."""
    project = tmp_path / "project"
    for folder in (".git/objects", ".git/refs/heads"):
        (project / folder).mkdir(parents=True)
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (project / "apm.yml").write_text(
        "name: demo\nversion: 0.1.0\ntarget: copilot\n",
        encoding="utf-8",
    )
    return project


def test_ci_replays_only_the_manifest_target_over_a_config_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inject_config
) -> None:
    """In CI the config default is no personal harness: only the team target deploys."""
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    _clear_ci(monkeypatch)
    inject_config({"install_target": "claude"})
    project = _config_default_project(tmp_path)

    def ctx_for(root: Path):
        ctx = _make_ctx(root)
        ctx.project_root = project
        ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")
        return ctx

    # Control: outside CI the same config default is the developer's personal harness.
    local = ctx_for(tmp_path / "local")
    run(local)
    assert local.personal_targets == ("claude",)

    monkeypatch.setenv("CI", "true")
    shutil.rmtree(project / ".claude", ignore_errors=True)
    ctx = ctx_for(tmp_path / "ci")
    run(ctx)

    assert not ctx.personal_targets
    assert [target.name for target in ctx.targets] == ["copilot"]
    assert (project / ".github").is_dir()
    assert not (project / ".claude").exists()


@pytest.mark.parametrize("ci", [False, True], ids=["local", "ci"])
def test_manifest_target_wins_over_config_default_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ci: bool
) -> None:
    """apm.yml target keeps precedence over config default target, in CI too."""
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    _clear_ci(monkeypatch)
    if ci:
        monkeypatch.setenv("CI", "true")
    # A git checkout: outside git there is no personal harness at all (I5).
    project = _config_default_project(tmp_path)
    ctx = _make_ctx(tmp_path)
    ctx.project_root = project
    ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")

    with patch("apm_cli.config.get_install_target", return_value="claude"):
        run(ctx)

    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.install.harness_overlay import SOURCE_CONFIG
    from apm_cli.models.apm_package import package_target_selection

    # The manifest still wins the TEAM set (what apm.lock.yaml records); the
    # config default is the developer's own personal harness (#5955).
    split = split_declared_targets(package_target_selection(ctx.apm_package), ctx.target_override)
    assert list(split.team) == ["copilot"]
    assert ctx.targets[0].name == "copilot"
    assert (project / ".github").is_dir()
    if ci:
        # CI replays the team set only: the config default deploys nowhere (T7).
        assert not ctx.personal_targets
        assert [target.name for target in ctx.targets] == ["copilot"]
        return
    assert ctx.personal_targets == ("claude",) and ctx.personal_source == SOURCE_CONFIG
    assert [target.name for target in ctx.targets] == ["copilot", "claude"]


def test_cli_target_wins_over_config_default_target(tmp_path: Path) -> None:
    """An explicit --target selector keeps precedence over the config default.

    Regression trap for the top slot of the precedence chain
    (CLI --target > apm.yml > apm config target > auto-detect). The guard in
    phases/targets.py only consults the configured default when
    ``ctx.target_override`` is unset; if that guard regresses, a config default
    would clobber an explicit CLI selection.
    """
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    ctx = _make_ctx(tmp_path, target_override="copilot")
    ctx.project_root = project
    ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")

    with patch("apm_cli.config.get_install_target", return_value="claude"):
        run(ctx)

    assert [target.name for target in ctx.targets] == ["copilot"]
    assert (project / ".github").is_dir()


def test_config_default_target_provenance_names_config_source(tmp_path: Path, capsys: Any) -> None:
    """A config-default install reports 'apm config target' as its provenance.

    Without the provenance discriminant the bare `apm install` resolution path
    misattributes a configured default to the `--target` flag.
    """
    from apm_cli.install.phases.targets import run
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    from apm_cli.core.command_logger import InstallLogger

    ctx = _make_ctx(tmp_path)
    ctx.project_root = project
    ctx.apm_package = APMPackage.from_apm_yml(project / "apm.yml")
    # The command logger owns the Targets line, so a real one prints it.
    ctx.logger = InstallLogger()

    with patch("apm_cli.config.get_install_target", return_value="claude"):
        run(ctx)

    out = capsys.readouterr().out
    assert "source: apm config target" in out
    assert "source: --target flag" not in out
    assert ctx.target_override == "claude"  # governance parity preserved


# ---------------------------------------------------------------------------
# TestProjectScopeGateForCowork
# ---------------------------------------------------------------------------


class TestProjectScopeGateForCowork:
    """Tests for the project-scope cowork gate in phases/targets.py."""

    def test_project_scope_with_cowork_raises_system_exit(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        cowork_target = _make_cowork_target(tmp_path / "cowork")
        ctx = _make_ctx(tmp_path, scope=InstallScope.PROJECT)

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[cowork_target],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            pytest.raises(SystemExit),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)

    def test_project_scope_with_cowork_logs_error_before_exit(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        cowork_target = _make_cowork_target(tmp_path / "cowork")
        ctx = _make_ctx(tmp_path, scope=InstallScope.PROJECT)

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[cowork_target],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            pytest.raises(SystemExit),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        # Check that the error was logged with --global hint
        error_calls = ctx.logger.error.call_args_list
        assert len(error_calls) >= 1
        msg = str(error_calls[0])
        assert "--global" in msg

    def test_project_scope_with_cowork_no_mkdir_before_exit(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        cowork_target = _make_cowork_target(tmp_path / "cowork")
        ctx = _make_ctx(tmp_path, scope=InstallScope.PROJECT)

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[cowork_target],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            pytest.raises(SystemExit),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        assert not (ctx.project_root / "copilot-cowork").exists()

    def test_user_scope_with_cowork_does_not_raise(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        cowork_target = _make_cowork_target(tmp_path / "cowork")
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER)

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[cowork_target],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)

        assert ctx.targets == [cowork_target]
        assert not (tmp_path / "cowork").exists()

    @pytest.mark.parametrize(
        ("selected", "expected"),
        [(("claude", "opencode"), "opencode (hooks)"), (("claude",), None)],
    )
    def test_user_scope_warns_only_for_selected_targets(
        self, tmp_path: Path, inject_config: Any, selected, expected
    ) -> None:
        """'install -g' names primitives only its selected targets skip (#3994)."""
        inject_config({})
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER)
        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[KNOWN_TARGETS[name] for name in selected],
            ),
            patch("apm_cli.core.target_detection.detect_target"),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        warnings = [c.args[0] for c in ctx.logger.warning.call_args_list]
        scoped = [w for w in warnings if w.startswith("User scope does not deploy")]
        if expected is None:
            assert scoped == []
        else:
            assert len(scoped) == 1 and expected in scoped[0] and "claude" not in scoped[0]

    def test_project_scope_non_cowork_target_unaffected(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({})
        copilot = KNOWN_TARGETS["copilot"]
        ctx = _make_ctx(tmp_path, scope=InstallScope.PROJECT)

        from apm_cli.core.target_detection import ResolvedTargets

        _v2_result = ResolvedTargets(
            targets=["copilot"],
            source="auto-detect from .github/copilot-instructions.md",
            auto_create=True,
        )

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[copilot],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            patch(
                "apm_cli.core.target_detection.resolve_targets",
                return_value=_v2_result,
            ),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)

        assert ctx.targets == [copilot]
        assert (ctx.project_root / ".github").is_dir()


# ---------------------------------------------------------------------------
# TestAutoCreateSkipForDynamicRoot
# ---------------------------------------------------------------------------


class TestAutoCreateSkipForDynamicRoot:
    """Tests for auto-create directory skipping with dynamic-root targets."""

    def test_dynamic_root_target_skips_mkdir(self, tmp_path: Path, inject_config: Any) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        cowork_target = _make_cowork_target(tmp_path / "cowork")
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER)
        ctx.target_override = "copilot-cowork"

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[cowork_target],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        assert not (ctx.project_root / "copilot-cowork").exists()

    def test_static_root_target_does_mkdir(self, tmp_path: Path, inject_config: Any) -> None:
        inject_config({})
        copilot = KNOWN_TARGETS["copilot"]
        ctx = _make_ctx(tmp_path, scope=InstallScope.PROJECT)
        ctx.target_override = "copilot"

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=[copilot],
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        assert (ctx.project_root / ".github").exists()


# ---------------------------------------------------------------------------
# TestCoworkResolutionErrorHandling
# ---------------------------------------------------------------------------


class TestCoworkResolutionErrorHandling:
    """Tests for CoworkResolutionError catch in phases/targets.py run()."""

    def test_resolution_error_raises_system_exit(self, tmp_path: Path, inject_config: Any) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER, target_override="copilot-cowork")

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                side_effect=CoworkResolutionError("Multiple OneDrive mounts detected"),
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
        ):
            with pytest.raises(SystemExit) as exc_info:
                from apm_cli.install.phases.targets import run

                run(ctx)
            assert exc_info.value.code == 1

    def test_resolution_error_logs_message_no_traceback(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER, target_override="copilot-cowork")
        error_msg = "Multiple OneDrive mounts detected:\n  - /a\n  - /b"

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                side_effect=CoworkResolutionError(error_msg),
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            pytest.raises(SystemExit),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)

        ctx.logger.error.assert_called_once_with(error_msg, symbol="cross")

    def test_resolution_error_no_logger_still_exits(
        self, tmp_path: Path, inject_config: Any
    ) -> None:
        inject_config({"experimental": {"copilot_cowork": True}})
        ctx = _make_ctx(tmp_path, scope=InstallScope.USER, target_override="copilot-cowork")
        ctx.logger = None

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                side_effect=CoworkResolutionError("test"),
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
        ):
            with pytest.raises(SystemExit) as exc_info:
                from apm_cli.install.phases.targets import run

                run(ctx)
            assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# TestCoworkLinuxSpecificMessage (P3)
# ---------------------------------------------------------------------------


class TestCoworkLinuxSpecificMessage:
    """P3: Linux users see a Linux-specific error; others see the generic one."""

    def _run_cowork_no_onedrive(
        self, tmp_path: Path, inject_config, platform_value: str
    ) -> MagicMock:
        """Run the targets phase with cowork flag ON but resolver returning None.

        Returns the ctx mock so callers can inspect logger calls.
        """
        inject_config({"experimental": {"copilot_cowork": True}})
        ctx = _make_ctx(
            tmp_path,
            scope=InstallScope.USER,
            target_override="copilot-cowork",
        )

        # resolve_targets returns NO cowork target (resolver returned None
        # during target resolution) -- this triggers the flag-ON-but-no-path branch.
        from apm_cli.integration.targets import KNOWN_TARGETS

        non_cowork = [KNOWN_TARGETS["copilot"]]

        with (
            patch(
                "apm_cli.integration.targets.resolve_targets",
                return_value=non_cowork,
            ),
            patch(
                "apm_cli.core.target_detection.detect_target",
            ),
            patch("sys.platform", platform_value),
            pytest.raises(SystemExit),
        ):
            from apm_cli.install.phases.targets import run

            run(ctx)
        return ctx

    def test_linux_message_contains_no_auto_detection(self, tmp_path: Path, inject_config) -> None:
        ctx = self._run_cowork_no_onedrive(tmp_path, inject_config, "linux")
        msg = ctx.logger.error.call_args[0][0]
        assert "no auto-detection on Linux" in msg
        assert "APM_COPILOT_COWORK_SKILLS_DIR" in msg

    def test_darwin_message_does_not_contain_linux_phrase(
        self, tmp_path: Path, inject_config
    ) -> None:
        ctx = self._run_cowork_no_onedrive(tmp_path, inject_config, "darwin")
        msg = ctx.logger.error.call_args[0][0]
        assert "no auto-detection on Linux" not in msg
        assert "no OneDrive path detected" in msg

    def test_win32_message_does_not_contain_linux_phrase(
        self, tmp_path: Path, inject_config
    ) -> None:
        ctx = self._run_cowork_no_onedrive(tmp_path, inject_config, "win32")
        msg = ctx.logger.error.call_args[0][0]
        assert "no auto-detection on Linux" not in msg
        assert "no OneDrive path detected" in msg


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_a_root_created_before_a_later_root_fails_is_removed(tmp_path: Path) -> None:
    """A bundle install that cannot create a later root leaves no earlier one behind (#7295)."""
    from apm_cli.install.phases.targets import deploy_with_selected_roots

    locked = tmp_path / "locked"
    locked.mkdir()
    first = replace(KNOWN_TARGETS["cursor"], root_dir="made")
    second = replace(KNOWN_TARGETS["gemini"], root_dir="locked/blocked")
    locked.chmod(0o555)
    deployed: list[str] = []
    try:
        with pytest.raises(SystemExit):
            deploy_with_selected_roots(
                lambda **_kw: deployed.append("deploy") or {},
                [first, second],
                tmp_path,
                "cursor,gemini",
                False,
                None,
                False,
            )
    finally:
        locked.chmod(0o755)

    assert not (tmp_path / "made").exists()
    assert not (tmp_path / "locked" / "blocked").exists()
    assert deployed == []


@pytest.mark.parametrize(
    ("root", "claims", "recorded"),
    [
        (".gemini/config", [".gemini/settings.json"], False),
        (".gemini/config", [".gemini/config/skills/s/SKILL.md"], True),
        (".gemini", [".gemini/config/skills/s/SKILL.md"], True),
        (".claude", [".claude-other/x.md", ".claudex/y.md"], False),
        (".claude", ["~/.claude/agents/a.md"], True),
        ("/home/u/shared", ["/home/u/other/skills/s/SKILL.md"], False),
        ("/home/u/shared", ["/home/u/shared/skills/"], True),
        ("/home/u/shared", ["/home/u/shared-two/x.md"], False),
        ("C:\\u\\shared", ["C:/u/shared/skills/s/SKILL.md"], True),
    ],
)
def test_a_frozen_root_is_recorded_only_by_claims_below_its_whole_path(
    root: str, claims: list[str], recorded: bool
) -> None:
    """#7533 review: a frozen install creates a root only when the lock records a claim
    at or below its whole path, a segment boundary included (never its first component)."""
    from apm_cli.install.phases.targets import lock_records_under

    assert lock_records_under(root, claims) is recorded
