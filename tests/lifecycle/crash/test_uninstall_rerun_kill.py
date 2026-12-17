"""G8 (D-before, #6966): ``apm uninstall`` killed before its lockfile commit leaves
its crash record; the rerun replays it, as install and update do, and converges."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.kill_points import COMMAND_KILL_POINTS
from tests.lifecycle.crash.seam import KILLED, differences, run_kill_cell

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]


@pytest.mark.lifecycle_smoke
def test_an_uninstall_killed_before_its_commit_converges_on_rerun(tmp_path: Path) -> None:
    """The rerun used to stop on the record ('Run apm install') and exit 1."""
    point = COMMAND_KILL_POINTS[
        "uninstall-with-overlay/apm_cli.deps.lockfile_write_authority:_commit"
    ]
    cell = run_kill_cell(tmp_path, point, "before")
    assert cell.reached and cell.killed.returncode in KILLED, cell.killed.stderr[-600:]
    assert cell.rerun.returncode == 0, cell.rerun.stderr[-600:]
    own, control = cell.roots
    assert not differences(cell.converged, control, cell.converged_after_rerun, own)


def test_trap_an_uninstall_killed_after_its_commit_reruns_with_no_false_advice(
    tmp_path: Path,
) -> None:
    """Regression trap, not a fix (QL ruling (B), #6966 G8 D-after): a kill after the
    lockfile commit leaves the committed state and no record. The rerun names the
    package as not in apm.yml (exit 1), advises no rerun of the uninstall, and changes
    neither apm.yml nor apm.lock.yaml."""
    point = COMMAND_KILL_POINTS[
        "uninstall-with-overlay/apm_cli.deps.lockfile_write_authority:_commit"
    ]
    cell = run_kill_cell(tmp_path, point, "after")
    assert cell.reached and cell.killed.returncode in KILLED, cell.killed.stderr[-600:]
    output = cell.rerun.stdout + cell.rerun.stderr
    assert cell.rerun.returncode == 1, output[-600:]
    assert "was not found in apm.yml" in output, output[-600:]
    assert "Run 'apm uninstall" not in output, output[-600:]
    own = cell.roots[0]
    moved = differences(cell.after, own, cell.converged_after_rerun, own)
    assert not [d for d in moved if d.endswith(("apm.yml", "apm.lock.yaml"))], moved
