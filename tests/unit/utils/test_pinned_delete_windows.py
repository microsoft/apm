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
