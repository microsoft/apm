"""Law B on every OS: two edit-seam cells in the Windows compatibility gate.

The edit seam (tests/lifecycle/crash/edit_seam.py) loads a ``sitecustomize`` and
sends no signal, so unlike the SIGKILL kill points it can run on Windows too.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.crash.edit_points import EDIT_POINTS
from tests.lifecycle.crash.edit_seam import edit_law_problems, run_edit_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
]


@pytest.mark.parametrize(
    ("phase", "scenario", "side", "outcome"),
    [
        ("apm_cli.install.deploy_snapshot:DeployJournal.record", "install", "after", "faults"),
        ("apm_cli.deps.lockfile_write_authority:_commit", "targets-remove", "before", "faults"),
    ],
)
def test_a_save_mid_command_survives_on_every_os(
    tmp_path: Path, phase: str, scenario: str, side: str, outcome: str
) -> None:
    cell = run_edit_cell(tmp_path, EDIT_POINTS[(phase, scenario)], side, outcome)

    problems = edit_law_problems(cell)

    assert cell.reached, cell.result.stderr[-600:]
    assert cell.result.returncode != 0, cell.result.stdout[-600:]
    assert not problems, "\n".join(problems)
