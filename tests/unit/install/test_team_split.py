"""The run's one team split reads only a real --target as a request (#5955, #6612)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.target_detection import (
    CONFIG_TARGET_SOURCE,
    FLAG_TARGET_SOURCE,
    EffectiveTargetDecision,
)
from apm_cli.install.team_split import team_split
from apm_cli.models.apm_package import APMPackage

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-inferred-team-harness-set")]


def _ctx(tmp_path: Path, override, decision) -> SimpleNamespace:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: t\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    return SimpleNamespace(
        apm_package=APMPackage.from_apm_yml(manifest),
        project_root=tmp_path,
        scope=None,
        target_override=override,
        target_decision=decision,
    )


def test_before_the_targets_phase_the_override_is_the_cli_flag(tmp_path: Path) -> None:
    split = team_split(_ctx(tmp_path, "cursor", None))

    assert split is not None
    assert (split.team, split.outside, split.source) == ((), ("cursor",), FLAG_TARGET_SOURCE)


def test_a_config_default_is_never_split_as_a_flag(tmp_path: Path) -> None:
    decision = EffectiveTargetDecision("cursor", CONFIG_TARGET_SOURCE)

    split = team_split(_ctx(tmp_path, "cursor", decision))

    assert split is not None
    assert (split.team, split.outside) == (("claude",), ())


def test_a_real_flag_decision_is_still_split(tmp_path: Path) -> None:
    decision = EffectiveTargetDecision("cursor", FLAG_TARGET_SOURCE)

    split = team_split(_ctx(tmp_path, "cursor", decision))

    assert split is not None
    assert split.outside == ("cursor",)


def test_the_split_is_memoized_for_the_run(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, None, None)
    first = team_split(ctx)
    ctx.target_override = "cursor"

    assert team_split(ctx) is first


def _inferred_ctx(personal: tuple[str, ...]) -> SimpleNamespace:
    from apm_cli.core.target_detection import TargetSplit
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK
    from apm_cli.install.harness_overlay import SOURCE_UNTRACKED

    split = TargetSplit(None, ("claude",), (), INFERRED_FROM_LOCK, "inferred")
    return SimpleNamespace(
        target_split=split, personal_targets=personal, personal_source=SOURCE_UNTRACKED
    )


def test_an_inferred_run_names_the_team_and_yours_apart() -> None:
    from apm_cli.core.target_detection import ResolvedTargets
    from apm_cli.install.harness_overlay import selection_line

    resolved = ResolvedTargets(
        ["claude", "cursor"], "auto-detect from claude (.claude/), cursor (.cursor/)", True
    )

    line = selection_line(resolved, _inferred_ctx(("cursor",)))

    assert line == (
        "Targets: claude, cursor  (source: claude from apm.lock.yaml (team); "
        "cursor yours, untracked project folder, not in apm.lock.yaml)"
    )


def test_an_inferred_team_only_run_names_the_inferred_provenance() -> None:
    """I9: the line names the source the team notice names, never a detection."""
    from apm_cli.core.target_detection import ResolvedTargets
    from apm_cli.install.harness_overlay import selection_line

    resolved = ResolvedTargets(["claude"], "auto-detect from .claude/", True)

    line = selection_line(resolved, _inferred_ctx(()))

    assert line == "Targets: claude  (source: apm.lock.yaml (team))"


def test_user_scope_has_no_team_set_even_with_a_declared_manifest(tmp_path: Path) -> None:
    from apm_cli.core.scope import InstallScope

    ctx = _ctx(tmp_path, "cursor", EffectiveTargetDecision("cursor", FLAG_TARGET_SOURCE))
    ctx.scope = InstallScope.USER

    split = team_split(ctx)

    assert split is not None
    assert (split.mode, split.team, split.outside) == ("legacy", ("cursor",), ())


def test_a_service_split_uses_the_runs_inferred_team(tmp_path: Path) -> None:
    from apm_cli.core.target_detection import TargetSplit
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.team_split import split_against_team

    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    package = APMPackage.from_apm_yml(manifest)
    ctx = SimpleNamespace(
        apm_package=package,
        project_root=tmp_path,
        scope=None,
        target_split=TargetSplit(None, ("claude",), (), INFERRED_FROM_LOCK, "inferred"),
        inferred_team=InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK),
    )

    split = split_against_team(ctx, package, ["claude", "cursor"])

    assert (split.mode, split.team, split.outside) == ("inferred", ("claude",), ("cursor",))


def test_an_explicit_target_narrows_the_run_but_not_team_ownership() -> None:
    """#6616 (Copilot target_detection:1024): --target claude in an inferred
    {claude, cursor} team deploys claude only, yet cursor stays the team's, so a saved
    cursor is never made personal."""
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.harness_overlay import PersonalChoice, personal_targets

    inferred = InferredTeam(frozenset({"claude", "cursor"}), INFERRED_FROM_LOCK)
    split = split_declared_targets(None, "claude", inferred)

    assert (split.mode, split.team) == ("inferred", ("claude",))
    assert personal_targets(split, PersonalChoice(("cursor",), "saved")).harnesses == ()
