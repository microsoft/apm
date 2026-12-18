"""G8 (C, #6966): ``apm targets remove <last harness>`` publishes apm.yml with its
lockfile commit, so a kill before that commit leaves apm.yml as the user had it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import COMMAND_KILL_POINTS
from tests.lifecycle.crash.seam import KILLED, differences, run_kill_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]

_DEPLOY = "apm_cli.install.deploy_snapshot"


@pytest.mark.lifecycle_smoke
@pytest.mark.parametrize(
    ("phase", "side"),
    [
        ("DeployJournal.record", "before"),
        ("DeployJournal.record", "after"),
        ("DeployJournal.after_write", "after"),
    ],
)
def test_a_kill_before_the_lock_commit_leaves_apm_yml_unchanged(
    tmp_path: Path, phase: str, side: str
) -> None:
    """The removal's journal phases all run before its lockfile commit: apm.yml must
    still declare the harness after a kill there (it was published first, #6966 G8 C)."""
    point = COMMAND_KILL_POINTS[f"targets-remove-last/{_DEPLOY}:{phase}"]
    cell = run_kill_cell(tmp_path, point, side)
    assert cell.reached and cell.killed.returncode in KILLED, cell.killed.stderr[-600:]
    own = cell.roots[0]
    changed = [d for d in differences(cell.pre, own, cell.after, own) if "apm.yml" in d]
    assert not changed, changed
