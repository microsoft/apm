"""The #5838 bench journeys' pure scheduling and oracle-drift logic."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.benchmarks import journeys

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def test_a_wrong_or_drifting_oracle_fails_the_cell() -> None:
    good = {"deployed": "d1", "lockfile": "l1", "skills": 66, "files": 260}
    first = journeys.Sample(1.0, 0.0, True, {}, 0, oracle=good)
    drifted = journeys.Sample(1.0, 0.0, True, {}, 0, oracle={**good, "deployed": "d2"})
    short = journeys.Sample(1.0, 0.0, True, {}, 0, oracle={**good, "mismatch": "deployed 65"})

    assert journeys._oracle_mismatch(first, []) == ""
    assert "differs between samples" in journeys._oracle_mismatch(drifted, [first])
    assert journeys._oracle_mismatch(short, []) == "oracle: deployed 65"


def test_the_plugin_journeys_run_once_per_bench_run() -> None:
    fixture = journeys.Fixture(name="tree-10", template=Path("."), roots=(".",))
    wanted = list(journeys.PLUGIN_JOURNEYS)

    assert journeys._journeys_for(fixture, 0, True, wanted, []) == wanted
    assert journeys._journeys_for(fixture, 0, False, wanted, wanted) == []


def test_every_plugin_replay_journey_traces_the_verified_state_record() -> None:
    replays = [name for name in journeys.PLUGIN_JOURNEYS if "replay" in name]

    assert replays
    for name in replays:
        assert ("APM_INSTALL_FAST_PATH", "verdict") in journeys.JOURNEYS[name].env, name
