"""The crash grid's known-red set stays bounded, named and dated (#5515 O18, QL ruling)."""

from __future__ import annotations

import datetime

import pytest

from tests.lifecycle.crash.kill_points import KILL_POINTS, KNOWN_RED, KNOWN_RED_CEILING, SIDES

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_the_known_red_count_equals_the_ceiling_exactly() -> None:
    """Strict xfail fails a cell that turns green; its entry and the ceiling then drop together."""
    assert len(KNOWN_RED) == KNOWN_RED_CEILING, sorted(KNOWN_RED)


def test_each_known_red_cell_names_a_kill_point_its_bug_and_an_unexpired_review() -> None:
    today = datetime.date.today().isoformat()
    for (phase, side), (issue, expiry) in KNOWN_RED.items():
        assert phase in KILL_POINTS and side in SIDES, (phase, side)
        assert issue.startswith("#") and issue[1:].isdigit(), issue
        assert expiry >= today, f"{phase}:{side} known-red expired on {expiry}: review {issue}"
