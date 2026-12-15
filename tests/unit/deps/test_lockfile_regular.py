"""The one lockfile reader refuses a directory on every OS (#5666, #5678 review).

On Windows, opening a directory fails with ``PermissionError`` (EACCES) before
``fstat`` can judge it; the shared opener maps that to a non-regular refusal
when the path is not a regular file, and keeps a permission error on a regular
file as it is.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile_regular import LockfileNotRegularError, read_lockfile_text

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-read-only-lockfile-path", "P-LAW-filesystem.regular_files_only"),
]


def _refuse_open(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Make opening *path* fail the way Windows fails it for a directory (EACCES)."""
    real_open = os.open

    def open_(target, *args, **kwargs):
        if Path(target) == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_)


def test_a_directory_lockfile_is_refused_by_kind(tmp_path: Path) -> None:
    lock = tmp_path / "apm.lock.yaml"
    lock.mkdir()

    with pytest.raises(LockfileNotRegularError, match=r"\(it is a directory\)"):
        read_lockfile_text(lock)
    assert lock.is_dir()


def test_a_directory_that_fails_to_open_with_eacces_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "apm.lock.yaml"
    lock.mkdir()
    _refuse_open(monkeypatch, lock)

    with pytest.raises(LockfileNotRegularError, match=r"\(it is a directory\)"):
        read_lockfile_text(lock)


def test_a_permission_error_on_a_regular_lockfile_stays_a_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "apm.lock.yaml"
    lock.write_text("lockfile_version: '1'\n", encoding="utf-8")
    _refuse_open(monkeypatch, lock)

    with pytest.raises(PermissionError) as raised:
        read_lockfile_text(lock)
    assert not isinstance(raised.value, LockfileNotRegularError)


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="needs AF_UNIX")
def test_a_socket_at_the_lockfile_path_is_the_named_refusal() -> None:
    """#5622 review: opening a socket fails before the descriptor check; it is still the
    named not-a-regular-file refusal, never a bare OSError."""
    import shutil
    import socket
    import tempfile

    # AF_UNIX paths are length-capped: a short POSIX root; Windows has no /tmp.
    directory = Path(tempfile.mkdtemp(dir=None if os.name == "nt" else "/tmp"))
    path = directory / "apm.lock.yaml"
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(str(path))
        with pytest.raises(LockfileNotRegularError, match="socket"):
            read_lockfile_text(path)
    finally:
        server.close()
        shutil.rmtree(directory, ignore_errors=True)
