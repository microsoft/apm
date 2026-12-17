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
from tests.lifecycle.generator.team_shape_exec import execute
from tests.lifecycle.known import KnownFailure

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
    chosen = {row.id for row in rows if dict(row.cell) in _ESCAPED}
    for team in ts.TEAM_SHAPES:
        chosen.add(next(row.id for row in rows if row.cell["TEAM"] == team))
    return frozenset(chosen)


SMOKE = _smoke()
# A failed lockfile commit leaves uninstall's deletions and apm.yml edit, names no
# converging remedy and still prints a completion line (QL ruling on #6966: prune,
# which names 'apm prune', is designed partial progress and passes).
KNOWN: dict[str, KnownFailure] = {
    "TS|TEAM=explicit|OP=uninstall|NAMED=none|FAULT=lock-write": KnownFailure(
        "#6966",
        "a failed uninstall lockfile commit names no remedy and prints Uninstall complete",
        r"failed_command_preserves_state: (exit 1 but changed |\(ii\) the failure output "
        r"names no remedy)|exit 1 but printed '\[\*\] Uninstall complete",
    )
}


def _params():
    pattern = os.environ.get("TS_FILTER")
    for row in ts.rows():
        if pattern and not (re.search(pattern, row.key) or re.search(pattern, row.id)):
            continue
        marks = [pytest.mark.lifecycle_smoke] if row.id in SMOKE else []
        if row.key in KNOWN:
            marks.append(KNOWN[row.key].mark())
        yield pytest.param(row, id=row.id, marks=marks)


@pytest.mark.parametrize("row", _params())
def test_team_shape_row(tmp_path: Path, row: ts.TsRow) -> None:
    outcome = execute(tmp_path, row)
    assert outcome.asserted, row.key
    if outcome.problems:
        lines = [f"{row.key}:", *(f"  {line}" for line in outcome.problems)]
        raise AssertionError("\n".join([*lines, f"args={outcome.evidence}"]))
