"""The Windows retirement deletes only the file it hashed (#6836 review FWc6S).

PROMISE: a personal file edited in place after its hash is read is kept, never
deleted, on the Windows branch too, as the POSIX stat-token check keeps it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apm_cli.utils import pinned_delete

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _edit_after_the_hash(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """The file is rewritten in place right after its bytes are read (the read handle's
    close), at the I/O boundary: one shot, never through the owner's hashing."""
    real_open = open
    fired = []

    class _ReadThenEdit:
        def __init__(self, handle) -> None:
            self._handle = handle

        def __enter__(self):
            return self._handle.__enter__()

        def __exit__(self, *exc) -> bool | None:
            closed = self._handle.__exit__(*exc)
            target.write_bytes(target.read_bytes() + b"edited after the hash\n")
            return closed

    def _open(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if fired or Path(file) != target or "r" not in mode:
            return handle
        fired.append(file)
        return _ReadThenEdit(handle)

    monkeypatch.setattr(pinned_delete, "open", _open, raising=False)


def test_a_file_edited_after_its_hash_is_kept_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / ".agents" / "skills" / "review" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"receipted bytes\n")
    expected = hashlib.sha256(b"receipted bytes\n").hexdigest()
    _edit_after_the_hash(monkeypatch, target)

    outcome = pinned_delete._retire_windows(target, expected)

    assert outcome == "edited"
    assert target.read_bytes() == b"receipted bytes\nedited after the hash\n"


def test_an_unchanged_file_is_deleted_on_windows(tmp_path: Path) -> None:
    """Control: the receipted bytes, untouched, are retired."""
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "deleted"
    assert not target.exists()


@pytest.mark.parametrize("replacement", ["directory", "link"])
def test_a_receipted_file_replaced_by_another_entry_is_kept_on_windows(
    tmp_path: Path, replacement: str
) -> None:
    """#6836 FYurY: ``missing`` is reserved for an absent entry. A directory or link
    that took the receipted name is kept and named (``edited``), as on POSIX, so
    its receipt and exclude line stay and the path never becomes stageable."""
    target = tmp_path / ".github" / "instructions" / "mine.instructions.md"
    target.parent.mkdir(parents=True)
    if replacement == "directory":
        target.mkdir()
    else:
        (tmp_path / "elsewhere.md").write_bytes(b"receipted bytes\n")
        target.symlink_to(tmp_path / "elsewhere.md")

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "edited"
    assert target.is_symlink() or target.is_dir()


def test_an_absent_receipted_file_is_missing_on_windows(tmp_path: Path) -> None:
    """Control: nothing at the receipted name reads as ``missing``."""
    outcome = pinned_delete._retire_windows(tmp_path / "gone.md", "0" * 64)

    assert outcome == "missing"


def test_an_unchanged_file_is_deleted_when_the_path_stat_lags_the_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6868 (t4a Windows red): on NTFS a path stat may come from a lazily updated
    directory entry. The recheck compares a handle stat with the handle stat the
    token came from, so an unchanged file is retired, never kept as 'edited'."""
    import os

    target = tmp_path / "SKILL.md"
    target.write_bytes(b"receipted bytes\n")
    real_lstat = os.lstat

    class _Stale:
        def __init__(self, status: os.stat_result) -> None:
            self._status = status

        def __getattr__(self, name: str):
            if name == "st_mtime_ns":
                return self._status.st_mtime_ns - 1_000_000_000  # the lagging entry
            return getattr(self._status, name)

    def lagging_lstat(path, *args, **kwargs):
        status = real_lstat(path, *args, **kwargs)
        return _Stale(status) if os.fspath(path) == os.fspath(target) else status

    monkeypatch.setattr(os, "lstat", lagging_lstat)

    outcome = pinned_delete._retire_windows(
        target, hashlib.sha256(b"receipted bytes\n").hexdigest()
    )

    assert outcome == "deleted"
    assert not target.exists()
