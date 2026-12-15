"""Resolution staging activity locks under filelock 4.3 (AUD L2).

The activity lock marks an install session as active. Its lock file can be
removed by filelock itself (Windows) or remain (POSIX); whatever filelock does,
a symlinked lock path is refused, a missing file after release is not an
issue, and only a lock nobody holds counts as abandoned.
"""

from __future__ import annotations

import multiprocessing
import sys
import uuid
from pathlib import Path

import pytest

from apm_cli.install.resolution_staging import STAGING_DIR_NAME, ResolutionStagingSession

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-process-interrupt-signals", "P-OWN-user-facing-output-diagnostics"),
]


def _session(tmp_path: Path) -> ResolutionStagingSession:
    modules = tmp_path / "apm_modules"
    (modules / "package").mkdir(parents=True)
    return ResolutionStagingSession(modules)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
@pytest.mark.parametrize(
    ("inside", "refusal"),
    [
        pytest.param(True, "Refusing symlinked staging lock", id="target-inside-staging"),
        pytest.param(False, "outside the allowed base directory", id="target-outside"),
    ],
)
def test_a_symlinked_activity_lock_is_refused_before_filelock(
    tmp_path: Path, inside: bool, refusal: str
) -> None:
    session = _session(tmp_path)
    lock_path = session._staging_lock_path
    lock_path.parent.mkdir(parents=True)
    victim = (lock_path.parent if inside else tmp_path) / "victim"
    victim.write_bytes(b"keep\n")
    lock_path.symlink_to(victim)

    with pytest.raises(ValueError, match=refusal):
        session.prepare_path(session._modules_dir / "package")

    assert victim.read_bytes() == b"keep\n"
    assert lock_path.is_symlink()


def test_a_lock_file_filelock_already_removed_is_not_an_issue(tmp_path: Path) -> None:
    """Windows filelock deletes the file on release; APM's cleanup must not report it."""
    session = _session(tmp_path)
    session.prepare_path(session._modules_dir / "package")
    lock_path = session._staging_lock_path
    assert lock_path.is_file()
    lock = session._staging_lock
    release = lock.release

    def release_and_remove(*args, **kwargs) -> None:
        release(*args, **kwargs)
        lock_path.unlink(missing_ok=True)  # as Windows filelock does on release

    lock.release = release_and_remove

    issues = session._release_staging_lock()

    assert issues == []
    assert not lock_path.exists()


def _hold_in_child(lock_path: str, held, done) -> None:
    from filelock import FileLock

    with FileLock(lock_path):
        held.set()
        done.wait(timeout=60)


def _orphan_lock(parent: Path) -> Path:
    lock_path = parent / f"{uuid.uuid4().hex[:12]}.lock"
    lock_path.write_bytes(b"")
    return lock_path


def test_only_an_unheld_activity_lock_counts_as_orphaned(tmp_path: Path) -> None:
    session = _session(tmp_path)
    parent = session._modules_dir / STAGING_DIR_NAME
    parent.mkdir()
    unheld = _orphan_lock(parent)
    held_path = _orphan_lock(parent)
    context = multiprocessing.get_context("spawn")
    held, done = context.Event(), context.Event()
    holder = context.Process(target=_hold_in_child, args=(str(held_path), held, done))
    holder.start()
    try:
        assert held.wait(timeout=60)
        issues = session._remove_abandoned_staging_roots()
        # Checked while the child still holds it: on Windows the child's own
        # release unlinks the file, so a later check proves nothing about the sweep.
        held_survived_sweep = held_path.exists()
    finally:
        done.set()
        holder.join(timeout=60)

    reported = {path.name: reason for path, reason in issues}
    assert reported == {unheld.name: "orphaned activity lock remains without a staging directory"}
    assert held_survived_sweep
    assert holder.exitcode == 0
