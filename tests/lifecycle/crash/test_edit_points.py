"""Concurrent-edit safety at every journaled phase and deferred commit (Law B, R9).

Each registered edit point lets an actor (the user) save apm.yml, a kept file and an
MCP entry of its own right before or
right after the first call of its phase; the command then succeeds or faults on
its lockfile commit and rolls back (a command may also refuse, naming the save).
The user's save must survive either way, and
a failed command must leave every other path as before (the I7 reference is the
state before the command plus the actor's writes).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.crash.edit_points import (
    DEFERRED_COMMIT,
    EDIT_POINTS,
    NO_LOCKFILE_COMMIT,
    OUTCOMES,
    SIDES,
)
from tests.lifecycle.crash.edit_seam import edit_law_problems, run_edit_cell
from tests.lifecycle.known import KnownFailure

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
]


def _possible(phase: str, scenario: str, side: str, outcome: str) -> bool:
    if scenario == "install-fails-after-deploy":  # the scenario's own fault is its end
        return outcome == "faults"
    if scenario in NO_LOCKFILE_COMMIT:  # no lockfile commit to fail
        return outcome == "succeeds"
    if outcome == "faults" and phase.endswith(".mark_commit"):
        return False  # mark_commit runs after the lockfile commit, which this outcome fails
    # The failing commit replaces the call: nothing runs after it.
    return not (phase == DEFERRED_COMMIT and side == "after" and outcome == "faults")


# The PR-smoke subset (<= 6 cells); the full matrix runs nightly. One per command
# family, the fault paths first: they are where a restore can overwrite a save.
SMOKE = frozenset(
    {
        "apm_cli.install.deploy_snapshot:DeployJournal.record:after:install:faults",
        "apm_cli.install.manifest_journal:ManifestJournal.publish:after:install-package:succeeds",
        "apm_cli.deps.lockfile_write_authority:_commit:before:targets-remove:faults",
        "apm_cli.core.team_targets:_write:after:targets-remove:faults",
        "apm_cli.deps.lockfile_write_authority:_commit:before:uninstall:succeeds",
        "apm_cli.security.executables:write_project_executables:after:approve:succeeds",
    }
)

# Cells red on a bug outside Law B (no concurrent actor needed). Strict: the fix flips them.
# The team-set writer's fix rides in #6970 (green with its src); #6970 drops the marks.
_S1 = KnownFailure(
    "#6970", "apm targets remove drops a trailing apm.yml comment", r"overwritten or lost"
)
_S2 = KnownFailure(
    "#6966", "a failed uninstall keeps its edits and prints success", r"left paths changed"
)
KNOWN_RED = {
    "apm_cli.core.team_targets:_write:before:targets-remove:succeeds": _S1,
    "apm_cli.core.team_targets:_write:before:targets-remove:faults": _S1,
    "apm_cli.deps.lockfile_write_authority:_commit:before:uninstall:faults": _S2,
}


def _cells() -> list:
    cells = []
    for key in sorted(EDIT_POINTS):
        for side in SIDES:
            for outcome in OUTCOMES:
                if not _possible(key[0], key[1], side, outcome):
                    continue
                cell = f"{key[0]}:{side}:{key[1]}:{outcome}"
                marks = [pytest.mark.lifecycle_smoke] if cell in SMOKE else []
                if cell in KNOWN_RED:
                    marks.append(KNOWN_RED[cell].mark())
                cells.append(pytest.param(key, side, outcome, id=cell, marks=marks))
    return cells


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
        assert "changed while" in output, output[-600:]
    assert not problems, "\n".join(problems)
