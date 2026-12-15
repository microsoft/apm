"""The owner lock of an install record: only contention means a live owner (#6383).

A reader steps aside for a record only while the process that wrote it holds
its owner lock. A filesystem that cannot lock at all (NFS without lockd
reports ENOLCK) must neither stop ``apm install`` from writing its record nor
make every crashed record look live forever: there the record has no live
owner, so readers fail closed and name the rerun.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from apm_cli.install.locking import (
    LifecycleBusyError,
    hold_record_owner,
    record_owner_alive,
    release_record_owner,
)

fcntl = pytest.importorskip("fcntl")

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _no_locks_here(monkeypatch: pytest.MonkeyPatch) -> None:
    def flock(fd: int, operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", flock)


def test_a_filesystem_without_locks_still_lets_install_write_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "manifest-key.json"
    _no_locks_here(monkeypatch)
    try:
        hold_record_owner(record)  # never LifecycleBusyError: nobody else holds it
        assert record_owner_alive(record) is False
        assert list(tmp_path.iterdir()) == [], "a stray owner file was left behind"
    finally:
        release_record_owner(record)


def test_a_filesystem_without_locks_never_makes_a_crashed_record_look_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "manifest-key.json"
    record.with_name(record.name + ".owner").write_bytes(b"")  # a killed install left it
    _no_locks_here(monkeypatch)
    assert record_owner_alive(record) is False


def test_an_owner_holding_the_lock_is_live_and_cannot_be_displaced(tmp_path: Path) -> None:
    """Real contention (flock is per open file): the owner is live, a second writer refused."""
    record = tmp_path / "manifest-key.json"
    owner = os.open(record.with_name(record.name + ".owner"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert record_owner_alive(record) is True
        with pytest.raises(LifecycleBusyError):
            hold_record_owner(record)
        fcntl.flock(owner, fcntl.LOCK_UN)
        assert record_owner_alive(record) is False
    finally:
        os.close(owner)
