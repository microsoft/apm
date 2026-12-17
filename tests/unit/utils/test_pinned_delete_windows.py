"""The Windows retirement deletes only the file it hashed (#6836 review FWc6S).

PROMISE: a personal file edited in place after its hash is read is kept, never
deleted, on the Windows branch too, as the POSIX stat-token check keeps it.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from apm_cli.utils import pinned_delete

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _edit_after_the_hash(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """The file is rewritten in place right after its bytes are hashed."""
    real = hashlib.sha256

    class _Hasher:
        def __init__(self, data: bytes = b"") -> None:
            self._digest = real(data)
            target.write_bytes(target.read_bytes() + b"edited after the hash\n")

        def hexdigest(self) -> str:
            return self._digest.hexdigest()

    monkeypatch.setattr(pinned_delete, "hashlib", type("H", (), {"sha256": _Hasher}))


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


@pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0, reason="root deletes anyway")
def test_a_file_the_os_refuses_to_delete_is_kept_as_denied(tmp_path: Path) -> None:
    """FU-6865a (#6865 review, pinned_delete:142): a delete the OS refuses raised out of
    the Windows retirement. On Windows another process holds the file open (a sharing
    violation); elsewhere its folder is not writable. It is kept as denied."""
    target = tmp_path / "rules" / "SKILL.md"
    target.parent.mkdir()
    target.write_bytes(b"receipted bytes\n")
    expected = hashlib.sha256(b"receipted bytes\n").hexdigest()
    if os.name == "nt":
        with target.open("rb"):  # held without delete sharing, as an editor might
            outcome = pinned_delete._retire_windows(target, expected)
    else:
        target.parent.chmod(0o500)
        try:
            outcome = pinned_delete._retire_windows(target, expected)
        finally:
            target.parent.chmod(0o755)

    assert outcome == "denied"
    assert target.read_bytes() == b"receipted bytes\n"
