"""A lockfile is read and replaced only as a regular file (#5619).

A FIFO at ``apm.lock.yaml`` would block every reader until some writer
appeared; a socket or device is never a lockfile. Every disk read of a
lockfile goes through :func:`read_lockfile_text` (or its byte twin
:func:`read_lockfile_bytes`), which never blocks, and
the writer refuses through :func:`refuse_non_regular`.
"""

from __future__ import annotations

import errno
import io
import os
import stat
from pathlib import Path

from ..utils.path_security import NotRegularFileError, open_regular_file
from .lockfile import LockfileRefusal


class LockfileNotRegularError(OSError, LockfileRefusal):
    """Raised instead of reading or replacing a lockfile that is not a regular file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            errno.EINVAL,
            f"{path} is not a regular file (it is {_kind(path)}). APM does not "
            "read or replace such a lockfile, so it was left unchanged.\n"
            "Remove it or replace it with a regular lockfile, then retry your "
            "original command.",
        )

    def __str__(self) -> str:
        return self.strerror


_KINDS = (
    (stat.S_ISDIR, "a directory"),
    (stat.S_ISFIFO, "a FIFO"),
    (stat.S_ISSOCK, "a socket"),
    (stat.S_ISCHR, "a device"),
    (stat.S_ISBLK, "a device"),
)


def _kind(path: Path) -> str:
    """What *path* is (following a link), named for the refusal; read only on that path."""
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return "not a file APM can read"
    return next((name for test, name in _KINDS if test(mode)), "a special file")


def _not_regular(path: Path) -> bool:
    """Whether *path* exists (following a link) and is not a regular file."""
    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def refuse_non_regular(path: Path) -> None:
    """Raise :class:`LockfileNotRegularError` when *path* exists but is not a regular file."""
    if _not_regular(path):
        raise LockfileNotRegularError(path)


def read_lockfile_text(path: Path) -> str:
    """Return the lockfile's text without ever blocking on it.

    A link is followed (lockfile link policy belongs to the writer,
    ``ensure_lockfile_writable``); a FIFO, socket, device or directory raises
    :class:`LockfileNotRegularError`. A missing file raises
    ``FileNotFoundError``.
    """
    return decode_lockfile_bytes(read_lockfile_bytes(path))


def decode_lockfile_bytes(data: bytes) -> str:
    """The text :func:`read_lockfile_text` returns for the lockfile bytes *data*."""
    # Universal newlines, like Path.read_text: a CRLF lockfile reads as LF.
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as text:
        return text.read()


def read_lockfile_bytes(path: Path) -> bytes:
    """Return the lockfile's exact bytes without ever blocking on it (#5666).

    The one lockfile opener: :func:`read_lockfile_text` decodes these bytes,
    and snapshots that restore or compare the file verbatim use them as is.
    """
    try:
        handle = open_regular_file(path, follow_links=True)
    except NotRegularFileError as exc:
        raise LockfileNotRegularError(path) from exc
    except OSError as exc:
        # A socket fails to open (ENXIO, EOPNOTSUPP) before any type check: name it.
        if _not_regular(path):
            raise LockfileNotRegularError(path) from exc
        raise
    with handle:
        return handle.read()
