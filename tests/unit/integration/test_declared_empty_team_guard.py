"""Guard (#6968): a declared ``targets: []`` is never read as undeclared.

Each owner below judges the manifest's target selection; ``None`` (no ``targets:``
key) and ``()`` / ``[]`` (a declared empty team) must stay distinct at every one.
A new owner that reads the selection belongs in this table.
"""

from pathlib import Path

import pytest

from apm_cli.policy.compilation_target import _check_compilation_target
from apm_cli.policy.schema import CompilationPolicy, CompilationTargetPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-team.team_harness_set_is_explicit")]


def _project(tmp_path: Path, declared: bool) -> Path:
    (tmp_path / ".claude").mkdir()
    targets = "targets: []\n" if declared else ""
    (tmp_path / "apm.yml").write_text(f"name: root\nversion: 0.0.0\n{targets}", encoding="utf-8")
    return tmp_path


def _audit_names(project: Path) -> list[str]:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import resolve_audit_targets

    return [p.name for p in resolve_audit_targets(project, lockfile=LockFile())]


def _export_patch_names(project: Path) -> list[str]:
    from apm_cli.commands.export_patch import _resolve_diff_targets
    from apm_cli.deps.lockfile import LockFile

    return [p.name for p in _resolve_diff_targets(project, LockFile())]


@pytest.mark.parametrize(
    "resolve", [_audit_names, _export_patch_names], ids=["audit", "export-patch"]
)
def test_a_declared_empty_team_resolves_no_detected_root(tmp_path: Path, resolve) -> None:
    assert resolve(_project(tmp_path, declared=True)) == []


@pytest.mark.parametrize(
    "resolve", [_audit_names, _export_patch_names], ids=["audit", "export-patch"]
)
def test_control_an_undeclared_team_outside_git_detects(tmp_path: Path, resolve) -> None:
    assert "claude" in resolve(_project(tmp_path, declared=False))


def test_the_target_policy_judges_a_declared_empty_team_but_not_an_undeclared_one() -> None:
    policy = CompilationPolicy(target=CompilationTargetPolicy(enforce="claude"))

    declared = _check_compilation_target((), policy)
    undeclared = _check_compilation_target(None, policy)

    assert (declared.passed, undeclared.passed) == (False, True)


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [("targets: []\n", []), ("", ["cursor"])],
    ids=["declared-empty", "undeclared-uses-the-run"],
)
def test_the_team_selection_keeps_a_declared_empty_team(tmp_path: Path, declaration, expected):
    from types import SimpleNamespace

    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.overlay_policy import team_selection
    from apm_cli.models.apm_package import APMPackage

    manifest = tmp_path / "apm.yml"
    manifest.write_text(f"name: root\nversion: 0.0.0\n{declaration}", encoding="utf-8")
    ctx = SimpleNamespace(
        apm_package=APMPackage.from_apm_yml(manifest),
        target_decision=EffectiveTargetDecision(["cursor"], "auto-detect"),
    )

    assert team_selection(ctx) == expected


@pytest.mark.parametrize(("declared", "expected"), [(True, False), (False, True)])
def test_pack_routes_claude_rules_only_for_a_team_that_deploys_claude(
    tmp_path: Path, declared: bool, expected: bool
) -> None:
    """Plugin-format `apm pack`: a declared empty team ships no synthesized Claude rules,
    even with a personal .claude/ folder; an undeclared one keeps its detection."""
    from apm_cli.bundle.claude_routed_rules import _producer_deploys_claude

    assert _producer_deploys_claude(_project(tmp_path, declared=declared)) is expected
