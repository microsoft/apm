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


def test_an_uninstall_after_a_killed_install_replays_it_first_then_uninstalls(
    tmp_path: Path,
) -> None:
    """G8 D-before ordering (#6966): uninstall no longer stops on a killed install's
    record. It replays that install's record first (apm.yml back to its pre-install
    bytes), then uninstalls: exit 0 (it used to stop on the record, exit 1), the package gone from apm.yml and the lockfile."""
    from tests.lifecycle.crash import seam

    command = seam.candidate_command()
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(seam._PREAMBLE, encoding="utf-8")
    log = tmp_path / "hits.log"
    world = seam.build(tmp_path / "world", "install-package")
    phase = "apm_cli.install.manifest_journal:ManifestJournal.publish:after"
    with world.sel.serve() as served:
        env = seam._env(world, served)
        seam.require_setup(world.setup, [seam._run(command, world, a, env) for a in world.setup])
        faulted = {
            **env,
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_KILL_PHASE": phase,
            "APM_TEST_KILL_LOG": str(log),
        }
        killed = seam._run(command, world, world.command, faulted, why="the seam SIGKILLs")
        assert killed.returncode in KILLED and phase in log.read_text(encoding="ascii")
        result = seam._run(command, world, ("uninstall", "fixture-org/pkg"), env)
    assert result.returncode == 0, result.stdout + result.stderr
    manifest = (world.project / "apm.yml").read_text(encoding="utf-8")
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "fixture-org/pkg2" not in manifest, manifest  # the install's add was rolled back
    assert "fixture-org/pkg\n" not in manifest and "fixture-org/pkg:" not in lock, lock
