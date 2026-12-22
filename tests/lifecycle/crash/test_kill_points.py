"""Crash convergence at every journaled phase (#5515 O18).

Each registered kill point SIGKILLs ``apm`` right before and right after the
first call of its journal phase. The durable state left behind must equal the
state before the command or the state an uninterrupted run converges to, and
one rerun must converge (law ``transaction.failed_command_preserves_state``,
extended). Known-red cells cite their bug and expiry in
``tests/lifecycle/crash/kill_points.py`` and are never credited.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import KILL_POINTS, KNOWN_RED, SIDES
from tests.lifecycle.crash.seam import (
    HIT,
    KILLED,
    law_problems,
    replay_witness,
    replayed,
    run_kill_cell,
)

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


def test_a_user_byte_changed_during_the_killed_run_breaks_the_law(tmp_path: Path) -> None:
    """Negative control of the R9 crash promise (QL ruling): at any kill instant no
    user-owned byte changes. A user file outside the command's write set changes
    while the killed install runs (the edit seam, at the kill phase): the law is red
    on that byte, never because the seam missed its phase. A dropped
    DeployJournal.restore alone is no longer a red: APM-owned files missing or left
    at the kill are allowed when the rerun converges (kill-instant atomicity is not
    the promise)."""
    import json

    point = KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.restore"]
    saved = [["~/.gitconfig", "\n# a user setting saved while apm ran\n"]]
    faults = {
        "APM_TEST_DROP_PHASE": point.phase,
        "APM_TEST_EDIT_PHASE": f"{point.phase}:before",
        "APM_TEST_EDIT_WRITES": json.dumps(saved),
    }
    cell = run_kill_cell(tmp_path, point, "after", extra_faults=faults)
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    problems = law_problems(cell)
    assert not any(problem.startswith("kill point not reached") for problem in problems), problems
    assert any(
        problem.startswith("the kill changed bytes outside the command's write set")
        and "differs: home/.gitconfig" in problem
        for problem in problems
    ), problems


def test_the_cache_oracle_replays_a_record_where_the_fast_path_applies(tmp_path: Path) -> None:
    """#6959 review (seam.py:356): the next-install oracle must be able to see the
    cache. A CI runner's GITHUB_ACTIONS reaches this seam's children and the owner
    then records nothing; the seam's env drops the owner's flags for every command,
    so the setup install records and the first next install replays that record."""
    result = replay_witness(tmp_path)

    assert result.returncode == 0, result.stderr[-1500:]
    assert HIT in result.stderr, result.stderr[-1500:]


def test_without_a_record_the_replay_witness_fails(tmp_path: Path) -> None:
    """Negative control: with the cache off (APM_NO_CACHE=1) the same next install
    replays nothing, so the witness above goes red."""
    result = replay_witness(tmp_path, {"APM_NO_CACHE": "1"})

    assert result.returncode == 0, result.stderr[-1500:]
    assert HIT not in result.stderr, result.stderr[-1500:]


_SKILLS_DISCARD = dataclasses.replace(
    KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.discard"], scenario="install-skills"
)


def test_a_record_written_after_a_kill_replays_the_converged_outcome(tmp_path: Path) -> None:
    """QL (#6959): the crash shape the cache exclusion stands on. In a skills-only
    world the rerun after a kill at DeployJournal.discard writes a verified-state
    record, the next install REPLAYS it, and the outcome (exit code, output, deployed
    bytes) equals the uninterrupted control's: crash recovery never records a false
    replay."""
    cell = run_kill_cell(tmp_path, _SKILLS_DISCARD, "before")

    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert replayed(cell.next_install), cell.next_install.stderr[-1500:]
    assert law_problems(cell) == []


def test_a_damaged_record_after_a_kill_is_never_replayed(tmp_path: Path) -> None:
    """Negative control: the record the rerun wrote is damaged before the next install,
    which then replays nothing and runs in full, to the same outcome as the control."""
    damaged: list[Path] = []

    def damage(home: Path) -> None:
        for record in sorted((home / ".apm" / "verdicts").glob("*.json")):
            record.write_bytes(b'{"damaged": ')
            damaged.append(record)

    cell = run_kill_cell(tmp_path, _SKILLS_DISCARD, "before", before_next=damage)

    assert damaged, "the rerun after the kill wrote no verified-state record"
    assert cell.next_install.returncode == 0, cell.next_install.stderr[-1500:]
    assert "[i] install fast path: " in cell.next_install.stderr, cell.next_install.stderr
    assert not replayed(cell.next_install), cell.next_install.stderr[-1500:]
    assert law_problems(cell) == []
