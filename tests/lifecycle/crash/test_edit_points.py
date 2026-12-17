"""Concurrent-edit safety at every journaled phase and deferred commit (Law B, R9).

Each registered edit point lets an actor (the user) save apm.yml right before or
right after the first call of its phase; the command then succeeds or faults on
its lockfile commit and rolls back (a command may also refuse, naming the save).
The user's save must survive either way, and
a failed command must leave every other path as before (the I7 reference is the
state before the command plus the actor's writes).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.edit_points import DEFERRED_COMMIT, EDIT_POINTS, OUTCOMES, SIDES
from tests.lifecycle.crash.edit_seam import edit_law_problems, run_edit_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam loads a sitecustomize"),
]


def _possible(phase: str, scenario: str, side: str, outcome: str) -> bool:
    if scenario == "install-fails-after-deploy":  # the scenario's own fault is its end
        return outcome == "faults"
    # The failing commit replaces the call: nothing runs after it.
    return not (phase == DEFERRED_COMMIT and side == "after" and outcome == "faults")


def _cells() -> list:
    return [
        pytest.param(key, side, outcome, id=f"{key[0]}:{side}:{key[1]}:{outcome}")
        for key in sorted(EDIT_POINTS)
        for side in SIDES
        for outcome in OUTCOMES
        if _possible(key[0], key[1], side, outcome)
    ]


@pytest.mark.parametrize(("key", "side", "outcome"), _cells())
def test_a_save_at_an_edit_point_survives_the_command(
    tmp_path: Path, key: tuple[str, str], side: str, outcome: str
) -> None:
    cell = run_edit_cell(tmp_path, EDIT_POINTS[key], side, outcome)

    problems = edit_law_problems(cell)

    output = cell.result.stdout + cell.result.stderr
    assert cell.reached, cell.result.stderr[-600:]
    if outcome == "faults":
        assert cell.result.returncode != 0, output[-600:]
    elif cell.result.returncode != 0:  # a refusal names the user's concurrent save
        assert "apm.yml changed while" in output, output[-600:]
    assert not problems, "\n".join(problems)
