"""The uninstall's pre-save owner snapshot never blocks the lock save (#6985 x RC1).

PROMISE: P-INV-I7 -- a personal-layer failure never aborts the team command: an I/O
error stat-ing this clone's overlay record degrades the snapshot to none, the
survivor lock is saved and the post-commit retirement names the record once.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def _empty_cleanup_outcome():
    from apm_cli.commands.uninstall.engine import IntegrationCleanupOutcome

    return IntegrationCleanupOutcome(counts={}, deployed_files={}, failed_paths=[], error_count=0)


def test_an_overlay_read_error_never_aborts_the_uninstall_lock_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An I/O error stat-ing this clone's overlay record (EIO: Path.is_file only absorbs
    ENOENT-class errors) degrades the snapshot to none; the survivor lock is saved and
    the post-commit retirement names the failure once.
    """
    import errno
    import subprocess
    from unittest.mock import MagicMock

    from apm_cli.commands.uninstall.cli import (
        _persist_uninstall_lockfile,
        _retire_personal_after_commit,
    )

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    record = tmp_path / ".git" / "apm" / "harness-overlay.json"
    record.parent.mkdir()
    record.write_bytes(b"{not json")  # unreadable: the retirement names it
    real_stat = os.stat

    def failing_stat(path, *args, **kwargs):  # only the followed stat Path.is_file makes
        followed = kwargs.get("follow_symlinks", True) and not kwargs.get("dir_fd")
        if followed and os.fspath(path).endswith("harness-overlay.json"):
            raise OSError(errno.EIO, "I/O error", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)
    lock_path = tmp_path / "apm.lock.yaml"
    logger = MagicMock()

    outcome = _persist_uninstall_lockfile(LockFile(), lock_path, logger, _empty_cleanup_outcome())
    retired = _retire_personal_after_commit(LockFile(), lock_path, logger, outcome.before)

    assert outcome.saved is True and outcome.before is None
    assert lock_path.is_file() and not LockFile.read(lock_path).dependencies
    warned = [call.args[0] for call in logger.warning.call_args_list]
    assert len(warned) == 1 and "harness-overlay.json" in warned[0], warned
    assert retired is True  # named, never a failed uninstall
