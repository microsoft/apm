"""Crash convergence at every journaled phase (#5515 O18).

Each registered kill point SIGKILLs ``apm`` right before and right after the
first call of its journal phase. The durable state left behind must equal the
state before the command or the state an uninterrupted run converges to, and
one rerun must converge (law ``transaction.failed_command_preserves_state``,
extended). Known-red cells cite their bug and expiry in
``tests/lifecycle/crash/kill_points.py`` and are never credited.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import KILL_POINTS, KNOWN_RED, SIDES
from tests.lifecycle.crash.seam import HIT, KILLED, law_problems, replay_witness, run_kill_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]


def _cells() -> list:
    cells = []
    for phase in sorted(KILL_POINTS):
        for side in SIDES:
            known = KNOWN_RED.get((phase, side))
            marks = [known[0].mark()] if known else []
            cells.append(pytest.param(phase, side, marks=marks, id=f"{phase}:{side}"))
    return cells


@pytest.mark.parametrize(("phase", "side"), _cells())
def test_a_kill_at_a_journal_phase_leaves_pre_or_converged_state(
    tmp_path: Path, phase: str, side: str
) -> None:
    cell = run_kill_cell(tmp_path, KILL_POINTS[phase], side)
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    problems = law_problems(cell)
    if problems:  # raised, not asserted: pytest would indent the evidence line
        raise AssertionError(
            f"crash law at {phase}:{side}:\n"
            + "\n".join(problems)
            + f"\nargs={list(KILL_POINTS[phase].scenario.split())}"
        )


def test_a_dropped_journal_phase_breaks_convergence(tmp_path: Path) -> None:
    """Negative control: a failed install whose DeployJournal.restore is dropped must not pass.

    The restore scenario fails the lockfile write itself, after every file is
    deployed and before apm.lock.yaml reaches disk, so rollback has files to
    undo that no lock covers whichever order the journal marks its commit in.
    """
    point = KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.restore"]
    cell = run_kill_cell(
        tmp_path, point, "after", extra_faults={"APM_TEST_DROP_PHASE": point.phase}
    )
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    problems = law_problems(cell)
    # Red on the law itself (the state after the kill, the rerun's exit or its
    # convergence), never because the seam missed its phase.
    assert problems, "dropping DeployJournal.restore must break the crash law"
    assert not any(problem.startswith("kill point not reached") for problem in problems), problems
    # More than the empty directories #6464 leaves even with restore: a deployed
    # file the dropped rollback did not undo.
    assert any("(vs pre: files or removals," in problem for problem in problems), problems


def test_the_cache_oracle_replays_a_record_where_the_fast_path_applies(tmp_path: Path) -> None:
    """#6959 review (seam.py:356): the next-install oracle must be able to see the
    cache. A CI runner's GITHUB_ACTIONS reaches this seam's children and the owner
    then records nothing; the oracle clears the owner's flags, so in the seam's env
    a converged install's next install replays its verified-state record."""
    result = replay_witness(tmp_path)

    assert result.returncode == 0, result.stderr[-1500:]
    assert HIT in result.stderr, result.stderr[-1500:]


def test_without_a_record_the_replay_witness_fails(tmp_path: Path) -> None:
    """Negative control: with the cache off (APM_NO_CACHE=1) the same next install
    replays nothing, so the witness above goes red."""
    result = replay_witness(tmp_path, {"APM_NO_CACHE": "1"})

    assert result.returncode == 0, result.stderr[-1500:]
    assert HIT not in result.stderr, result.stderr[-1500:]
