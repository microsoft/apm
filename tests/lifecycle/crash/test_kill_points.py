"""Crash convergence at every journaled phase (#5515 O18).

Each registered kill point SIGKILLs ``apm`` right before and right after the
first call of its journal phase. The durable state left behind must equal the
state before the command or the state an uninterrupted run converges to, and
one rerun must converge (law ``transaction.failed_command_preserves_state``,
extended). Known-red cells cite their bug and expiry in
``tests/lifecycle/crash/kill_points.py`` and are never credited.
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import (
    KILL_POINTS,
    KNOWN_RED,
    KNOWN_RED_CEILING,
    SIDES,
)
from tests.lifecycle.crash.seam import KILLED, law_problems, run_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]


def _cells() -> list:
    cells = []
    for phase in sorted(KILL_POINTS):
        for side in SIDES:
            known = KNOWN_RED.get((phase, side))
            marks = [pytest.mark.xfail(strict=True, reason=known[0])] if known else []
            cells.append(pytest.param(phase, side, marks=marks, id=f"{phase}:{side}"))
    return cells


@pytest.mark.parametrize(("phase", "side"), _cells())
def test_a_kill_at_a_journal_phase_leaves_pre_or_converged_state(
    tmp_path: Path, phase: str, side: str
) -> None:
    cell = run_cell(tmp_path, KILL_POINTS[phase], side)
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    assert law_problems(cell) == []


def test_a_dropped_journal_phase_breaks_convergence(tmp_path: Path) -> None:
    """Negative control: a failed install whose DeployJournal.restore is dropped must not pass."""
    point = KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.restore"]
    cell = run_cell(tmp_path, point, "after", extra_faults={"APM_TEST_DROP_PHASE": point.phase})
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    problems = law_problems(cell)
    assert any(problem.startswith("after the kill") for problem in problems), problems


def test_known_red_cells_are_bounded_named_and_unexpired() -> None:
    """QL ruling: at most the reviewed set, each citing its bug and a review date."""
    assert len(KNOWN_RED) <= KNOWN_RED_CEILING, sorted(KNOWN_RED)
    today = datetime.date.today().isoformat()
    for (phase, side), (issue, expiry) in KNOWN_RED.items():
        assert phase in KILL_POINTS and side in SIDES, (phase, side)
        assert issue.startswith("#") and issue[1:].isdigit(), issue
        assert expiry >= today, f"{phase}:{side} known-red expired on {expiry}: review {issue}"
