"""Run-scoped memo of :meth:`LockFile.read` results (#5838).

An install reads the same lockfile many times. Each read builds a fresh
``LockFile`` from the same document, so the memo keeps one immutable snapshot
(pickled bytes of the fully read, adopted lockfile) per document version and
returns an independent copy each time: mutating one result never reaches
another read.

A version is the staged entry this command's writer holds for the path
(compared by identity, so every stage is a new version), else the on-disk
file's ``(mtime_ns, ctime_ns, size, inode, device)``, so an external
rewrite is read again even when it restores the mtime (no API sets the
ctime); APM's own commits, removals and restores also forget the path
(:func:`forget_lockfile_read`). A symlink, a missing file or a removed
stage is never memoized. :func:`clear_lockfile_read_memo` runs at pipeline
start.
"""

from __future__ import annotations

import os
import pickle
import stat
import threading
from pathlib import Path
from typing import Any

_MEMO: dict[Path, tuple[tuple[str, Any], bytes]] = {}
_MEMO_LOCK = threading.Lock()


def read_version(path: Path) -> tuple[str, Any] | None:
    """The document version a read of *path* would see; ``None`` when not memoizable."""
    from .lockfile_write_authority import staged_entry

    entry = staged_entry(path)
    if entry is not None:
        return ("staged", entry)
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return ("disk", (info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino, info.st_dev))


def _same(left: tuple[str, Any], right: tuple[str, Any]) -> bool:
    if left[0] != right[0]:
        return False
    return left[1] is right[1] if left[0] == "staged" else left[1] == right[1]


def recall(path: Path, version: tuple[str, Any] | None):
    """An independent copy of the lockfile read at *version*, else ``None``."""
    if version is None:
        return None
    with _MEMO_LOCK:
        held = _MEMO.get(Path(os.path.abspath(path)))
    if held is None or not _same(held[0], version):
        return None
    return pickle.loads(held[1])  # noqa: S301 -- bytes this process pickled from its own read


def remember(path: Path, version: tuple[str, Any] | None, lock) -> None:
    """Keep *lock*, as read at *version*, for later reads of the same version."""
    if version is None or lock is None:
        return
    try:
        snapshot = pickle.dumps(lock, protocol=pickle.HIGHEST_PROTOCOL)
    except (pickle.PicklingError, TypeError, AttributeError):
        return
    with _MEMO_LOCK:
        _MEMO[Path(os.path.abspath(path))] = (version, snapshot)


def forget_lockfile_read(path: Path) -> None:
    """Forget the read remembered for *path*: APM just wrote, removed or restored it."""
    with _MEMO_LOCK:
        _MEMO.pop(Path(os.path.abspath(path)), None)


def clear_lockfile_read_memo() -> None:
    """Forget every remembered read (a new run starts from disk)."""
    with _MEMO_LOCK:
        _MEMO.clear()
