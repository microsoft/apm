"""A delete the OS refuses keeps the file as denied (FU-6865a, #6902).

PROMISE: a personal-file retirement never stops partway on a refused delete: the
file is kept, named, and the run goes on; a writable folder still deletes.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from apm_cli.utils import pinned_delete

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_POSIX_NOT_ROOT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root"
)
_BYTES = b"receipted bytes\n"
_RELATIVE = ".cursor/rules/a.mdc"


def _receipted(root: Path) -> Path:
    target = root / _RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes(_BYTES)
    return target


@_POSIX_NOT_ROOT
def test_a_delete_in_a_folder_apm_may_not_write_is_kept_as_denied(tmp_path: Path) -> None:
    """Red at 6510506d: os.unlink raised PermissionError out of retire_file."""
    target = _receipted(tmp_path)
    target.parent.chmod(0o500)
    try:
        outcome = pinned_delete.retire_file(tmp_path, _RELATIVE, hashlib.sha256(_BYTES).hexdigest())
    finally:
        target.parent.chmod(0o755)

    assert outcome == "denied"
    assert target.read_bytes() == _BYTES


@_POSIX_NOT_ROOT
def test_a_delete_in_a_writable_folder_is_deleted(tmp_path: Path) -> None:
    """Negative control: the same receipted file in a writable folder is retired."""
    target = _receipted(tmp_path)

    outcome = pinned_delete.retire_file(tmp_path, _RELATIVE, hashlib.sha256(_BYTES).hexdigest())

    assert outcome == "deleted"
    assert not target.exists()
