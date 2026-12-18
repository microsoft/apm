"""Crash convergence for the commands that had no kill point (G8, R9; #5515 O18).

``targets remove`` of the last team harness and ``update`` with a personal overlay
reach DeployJournal phases; ``uninstall`` (with an overlay), ``approve`` and
``targets add --local`` journal nothing, so each is killed on both sides of its
commit write (``kill_points.COMMAND_KILL_POINTS``, measured with a phase tracer).
The law is the crash grid's: after the kill the durable state (the personal
overlay record under ``.git/apm`` included) is the pre-state or the converged
state, and one rerun converges. Four cells run in PR smoke (``COMMAND_SMOKE``);
the nightly runs all.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import (
    COMMAND_KILL_POINTS,
    COMMAND_KNOWN_RED,
    COMMAND_SMOKE,
    SIDES,
    KillPoint,
)
from tests.lifecycle.crash.seam import KILLED, law_problems, run_kill_cell


def _settled_markers(found: list[str]):
    """A ``before_next`` hook: the settled markers (#7007) the rerun left in APM_HOME.
    The crash snapshots skip install-snapshots/, so the cells read it here."""

    def record(home: Path) -> None:
        found.extend(path.name for path in home.rglob("settled-*"))

    return record


pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-transaction.committed_command_finishes",
    ),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]


def _command_cells() -> list:
    cells = []
    for key in sorted(COMMAND_KILL_POINTS):
        for side in SIDES:
            marks = [pytest.mark.lifecycle_smoke] if (key, side) in COMMAND_SMOKE else []
            known = COMMAND_KNOWN_RED.get((key, side))
            if known:
                marks.append(known[0].mark())
            cells.append(pytest.param(key, side, marks=marks, id=f"{key}:{side}"))
    return cells


@pytest.mark.parametrize(("key", "side"), _command_cells())
def test_a_kill_in_a_command_without_kill_points_leaves_pre_or_converged_state(
    tmp_path: Path, key: str, side: str
) -> None:
    """G8 (R9): targets remove of the last team harness, uninstall and update with a
    personal overlay, approve and targets add --local, killed on both sides of
    each journal phase or commit write they reach."""
    point = COMMAND_KILL_POINTS[key]
    markers: list[str] = []
    overlay = key.startswith("update-with-overlay/")
    cell = run_kill_cell(
        tmp_path, point, side, before_next=_settled_markers(markers) if overlay else None
    )
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    assert not markers, f"the rerun left a settled marker: {markers}"
    problems = law_problems(cell)
    if problems:
        raise AssertionError(
            f"crash law at {key}:{side}:\n"
            + "\n".join(problems)
            + f"\nargs={list(cell.killed.command[1:])}"
        )


def test_a_changed_overlay_choice_after_a_targets_add_local_kill_stays_red(
    tmp_path: Path,
) -> None:
    """Mutation control of the semantic overlay compare (QL, G8): the overlay record
    drops only world identity stamps, so a real change to the personal harness choice
    left in the killed world (set here before the next install) still breaks the law
    on .git/apm/harness-overlay.json."""
    import json

    point = COMMAND_KILL_POINTS["targets-add-local/apm_cli.install.overlay_state_file:_write_state"]

    def change_choice(home: Path) -> None:
        record = home.parent / "work" / "app" / ".git" / "apm" / "harness-overlay.json"
        data = json.loads(record.read_text(encoding="utf-8"))
        data["choice"] = ["claude"]
        record.write_text(json.dumps(data), encoding="utf-8")

    cell = run_kill_cell(tmp_path, point, "after", before_next=change_choice)
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    record = tmp_path / "killed" / "work" / "app" / ".git" / "apm" / "harness-overlay.json"
    assert json.loads(record.read_text(encoding="utf-8"))["choice"] == ["claude"]
    problems = law_problems(cell)
    assert any("harness-overlay.json" in problem for problem in problems), problems


@pytest.mark.parametrize("side", SIDES)
def test_a_plain_install_after_a_killed_overlay_update_commit_finishes_it(
    tmp_path: Path, side: str
) -> None:
    """#7007 (QL): the next command after an update with a personal overlay killed at
    its deploy commit need not be update. A plain ``apm install`` settles the journal and
    finishes the run's after-commit steps (the personal receipt), and the install after
    it matches the control's: the crash law, with ``install`` as the rerun."""
    (key,) = [
        k
        for k in COMMAND_KILL_POINTS
        if k.startswith("update-with-overlay/") and "mark_commit" in k
    ]
    markers: list[str] = []
    cell = run_kill_cell(
        tmp_path,
        COMMAND_KILL_POINTS[key],
        side,
        rerun_command=("install",),
        before_next=_settled_markers(markers),
    )
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.rerun.returncode == 0, cell.rerun.stdout + cell.rerun.stderr
    assert not markers, f"the rerun left a settled marker: {markers}"
    problems = law_problems(cell)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("side", SIDES)
def test_a_recovery_killed_before_it_publishes_still_leaves_the_run_to_finish(
    tmp_path: Path, side: str
) -> None:
    """#7007 double fault (QL): update with a personal overlay killed at its deploy
    commit, then its recovery run killed after replay settled the commit, before its
    install pass starts (so before it writes the personal receipt). The settled marker
    outlives that second kill, so the next update still finishes the run, and the
    install after it matches the control's."""
    (key,) = [
        k
        for k in COMMAND_KILL_POINTS
        if k.startswith("update-with-overlay/") and "mark_commit" in k
    ]
    second = (
        "apm_cli.install.transaction:replay_before_install_entry:after"  # settled, nothing more
    )
    markers: list[str] = []
    cell = run_kill_cell(
        tmp_path,
        COMMAND_KILL_POINTS[key],
        side,
        second_kill=second,
        before_next=_settled_markers(markers),
    )
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.rerun.returncode == 0, cell.rerun.stdout + cell.rerun.stderr
    assert not markers, f"run 3 left a settled marker: {markers}"
    problems = law_problems(cell)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("side", SIDES)
def test_an_update_dropping_the_last_dependency_killed_at_its_commit_converges_on_one_rerun(
    tmp_path: Path, side: str
) -> None:
    """#7007 review: apm.yml drops its last dependency and update, killed at its deploy
    commit, has committed an empty lockfile. The rerun has no package and no service to
    update, yet it must still finish the killed run's after-commit steps (retire the
    personal overlay's files and receipt row) instead of saying there is nothing to do;
    and it leaves no settled marker."""
    point = KillPoint(
        "apm_cli.install.deploy_snapshot",
        "DeployJournal.mark_commit",
        "update-dropping-last-with-overlay",
    )
    markers: list[str] = []
    cell = run_kill_cell(tmp_path, point, side, before_next=_settled_markers(markers))
    assert cell.reached, cell.killed.stdout + cell.killed.stderr
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.rerun.returncode == 0, cell.rerun.stdout + cell.rerun.stderr
    assert "Finishing an interrupted update" in cell.rerun.stdout, cell.rerun.stdout
    assert cell.control.returncode == 0, cell.control.stdout + cell.control.stderr
    assert "Finishing an interrupted update" not in cell.control.stdout, cell.control.stdout
    assert not markers, f"the rerun left a settled marker: {markers}"
    problems = law_problems(cell)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("side", SIDES)
def test_a_recovery_killed_right_after_its_journal_is_settled_still_finishes_the_run(
    tmp_path: Path, side: str
) -> None:
    """#7007 review: update with a personal overlay killed at its deploy commit, then its
    recovery run killed right after replay deleted the settled journal. The settled marker
    was persisted before that delete, so the next update still finishes the run."""
    (key,) = [
        k
        for k in COMMAND_KILL_POINTS
        if k.startswith("update-with-overlay/") and "mark_commit" in k
    ]
    markers: list[str] = []
    cell = run_kill_cell(
        tmp_path,
        COMMAND_KILL_POINTS[key],
        side,
        second_kill="apm_cli.install.journal_modes:remove_store:after",
        before_next=_settled_markers(markers),
    )
    assert cell.killed.returncode in KILLED, cell.killed.stdout + cell.killed.stderr
    assert cell.rerun.returncode == 0, cell.rerun.stdout + cell.rerun.stderr
    assert not markers, f"run 3 left a settled marker: {markers}"
    problems = law_problems(cell)
    assert not problems, "\n".join(problems)
