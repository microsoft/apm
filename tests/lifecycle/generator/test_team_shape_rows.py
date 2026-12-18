"""Run every TS (team-shape) row through the real CLI and check the laws.

The full array runs in the nightly lifecycle suite; ``SMOKE`` (the two escaped
cells plus one row per team shape) runs in the PR lifecycle smoke shards.
``TS_FILTER`` (a regex over the row key or id) narrows a local run.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.lifecycle.generator import team_shape as ts
from tests.lifecycle.generator.team_shape_exec import execute, policy_refuses
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-INV-I2",
        "P-INV-I7",
        "P-INV-I8",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-outcome.status_matches_state",
    ),
]

# The escaped cells R2 names, then the first row of each team shape.
_ESCAPED = (
    {"TEAM": "explicit", "OP": "targets-remove", "NAMED": "member", "FAULT": "lock-write"},
    {"TEAM": "legacy-null", "OP": "targets-remove", "NAMED": "outsider", "FAULT": "none"},
)


def _smoke() -> frozenset[str]:
    rows = ts.rows()
    chosen = {row.id for row in rows if any(e.items() <= row.cell.items() for e in _ESCAPED)}
    for team in ts.TEAM_SHAPES:
        chosen.add(next(row.id for row in rows if row.cell["TEAM"] == team))
    return frozenset(chosen)


SMOKE = _smoke()
# A failed lockfile commit leaves uninstall's deletions and apm.yml edit, names no
# converging remedy and still prints a completion line (QL ruling on #6966: prune,
# which names 'apm prune', is designed partial progress and passes).
_UNINSTALL_LOCK_COMMIT = KnownFailure(
    "#6966",
    "a failed uninstall lockfile commit names no remedy and prints Uninstall complete",
    r"failed_command_preserves_state: (exit 1 but changed |\(ii\) the failure output "
    r"names no remedy)|exit 1 but printed '\[\*\] Uninstall complete",
)
# A declared targets: [] passes enforce, and allow is never judged once enforce is set
# (policy_checks._check_compilation_target).
_TARGET_POLICY = KnownFailure(
    "#6968",
    "compilation.target passes a declared [] under enforce and skips allow under enforce",
    r"POLICY=enforce(-and-allow)? with TEAM=\S+ exited 0, not refused",
)


# A personal-layer state write that fails after the lockfile commit (the state folder
# cannot be created on a first install, or its receipt cannot be rewritten by
# uninstall or prune) fails the command and keeps its writes.
_PERSONAL_SAVE_AFTER_COMMIT = KnownFailure(
    "#6982",
    "a personal-layer save failure after the lockfile commit fails the command, keeps writes",
    r"failed_command_preserves_state: |personal_failure_never_aborts_team: ",
)
_PERSONAL_AFTER_COMMIT_CELLS = {
    ("install", "personal-init"),
    ("uninstall", "personal-save"),
    ("prune", "personal-save"),
}


# A failed prune prints its remedy (error_detail, stdout) before the [x] report it
# remedies (stderr), glued to the [i] cleanup block: the remedy must follow its
# failure (QL ruling; G-REMEDIES).
_PRUNE_LOCK_COMMIT = KnownFailure(
    "#6993",
    "a failed prune lockfile commit names its remedy outside the failure report",
    r"failed_command_preserves_state: (exit 1 but changed |\(ii\) the failure output "
    r"names no remedy)",
)


# A failed install keeps the personal .git/info/exclude block it wrote for the files
# its journal rolled back (G-OVERLAY-STATE-WRITES, triage S-H2-3).
_EXCLUDE_AFTER_FAILED_INSTALL = KnownFailure(
    "#6980",
    "a failed install keeps the personal exclude block for files it rolled back",
    r"failed_command_preserves_state: (exit 1 but changed \.git/info/exclude|"
    r"\(i\) changed \.git/info/exclude|\(ii\) the failure output names no remedy)",
)


def _known(row: ts.TsRow) -> KnownFailure | None:
    cell = row.cell
    if (cell["OP"], cell["FAULT"]) == ("install", "lock-write") and cell["TEAM"] != "explicit":
        return _EXCLUDE_AFTER_FAILED_INSTALL
    if (cell["OP"], cell["FAULT"]) == ("uninstall", "lock-write"):
        return _UNINSTALL_LOCK_COMMIT
    if (cell["OP"], cell["FAULT"], cell["TEAM"]) == ("prune", "lock-write", "explicit"):
        return _PRUNE_LOCK_COMMIT
    if (cell["OP"], cell["FAULT"]) in _PERSONAL_AFTER_COMMIT_CELLS:
        return _PERSONAL_SAVE_AFTER_COMMIT
    if policy_refuses(row):
        return _TARGET_POLICY
    return None


def _params():
    pattern = os.environ.get("TS_FILTER")
    for row in ts.rows():
        if pattern and not (re.search(pattern, row.key) or re.search(pattern, row.id)):
            continue
        marks = [pytest.mark.lifecycle_smoke] if row.id in SMOKE else []
        known = _known(row)
        if known is not None:
            marks.append(known.mark())
        yield pytest.param(row, id=row.id, marks=marks)


@pytest.mark.parametrize("row", _params())
def test_team_shape_row(tmp_path: Path, row: ts.TsRow) -> None:
    outcome = execute(TeamWorld(tmp_path), tmp_path, row)
    assert outcome.asserted, row.key
    assert outcome.exit_code in (0, 1, 2), outcome.evidence  # I8, before the law lines
    if outcome.problems:
        lines = [f"{row.key}:", *(f"  {line}" for line in outcome.problems)]
        raise AssertionError("\n".join([*lines, f"args={outcome.evidence}"]))
