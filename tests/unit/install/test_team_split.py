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
