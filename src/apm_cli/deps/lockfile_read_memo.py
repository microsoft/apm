"""Run-scoped memo of :meth:`LockFile.read` results (#5838).

An install reads the same lockfile many times. Each read used to build a
fresh ``LockFile`` from the same document, so the memo keeps one immutable
snapshot (pickled bytes of the fully read, adopted lockfile) per document
version and returns an independent copy each time: mutating one result
never reaches another read.

A version is the staged entry this command's writer holds for the path
(compared by identity, so every stage is a new version), else the exact
text just read from disk through ``read_lockfile_text`` (whose link and
regular-file refusals run on every read; only parse, validation, build and
adoption are memoized). The key also carries what adoption reads besides
the bytes: whether the path is the user scope root, and the home directory. Keying on content, not on timestamps, means a
rewrite is always seen, whatever the filesystem's time granularity (NTFS
ticks, coarse kernel clocks, an mtime restored by ``utime``). APM's own
commits, removals and restores also forget the path. A missing file or a
removed stage is never memoized. :func:`clear_lockfile_read_memo` runs at
pipeline start.
"""

from __future__ import annotations

import os
import pickle
import threading
from pathlib import Path
from typing import Any, TypeVar

_T = TypeVar("_T")
_MEMO: dict[Path, tuple[tuple, bytes]] = {}
# The first disk read of each path this run: the bytes the run started with.
_RUN_START: dict[Path, bytes] = {}
_MEMO_LOCK = threading.Lock()


def _version(path: Path, kind: str, payload: Any) -> tuple[str, Any, tuple[bool, str]]:
    """*payload* plus the inputs adoption reads besides the bytes (user scope, home)."""
    from ..core.scope import is_user_scope_root

    return (kind, payload, (is_user_scope_root(path.parent), str(Path.home())))


def _same(left: tuple, right: tuple) -> bool:
    if left[0] != right[0] or left[2] != right[2]:
        return False
    return left[1] is right[1] if left[0] == "staged" else left[1] == right[1]


def recall(path: Path, kind: str, payload: Any):
    """An independent copy of the lockfile read from *payload*, else ``None``.

    *kind* is ``"staged"`` (the writer's staged entry, by identity) or
    ``"disk"`` (the exact text just read, compared in full).
    """
    if payload is None:
        return None
    version = _version(path, kind, payload)
    with _MEMO_LOCK:
        held = _MEMO.get(Path(os.path.abspath(path)))
    if held is None or not _same(held[0], version):
        return None
    return pickle.loads(held[1])  # noqa: S301 -- bytes this process pickled from its own read


def remember(path: Path, kind: str, payload: Any, lock: _T) -> _T:
    """Keep *lock*, as read from *payload*, for later reads of the same version; return it."""
    if lock is None or payload is None:
        return lock
    try:
        snapshot = pickle.dumps(lock, protocol=pickle.HIGHEST_PROTOCOL)
    except (pickle.PicklingError, TypeError, AttributeError):
        return lock
    version = _version(path, kind, payload)
    key = Path(os.path.abspath(path))
    with _MEMO_LOCK:
        _MEMO[key] = (version, snapshot)
        if kind == "disk":
            _RUN_START.setdefault(key, snapshot)
    return lock


def run_start_read(path: Path):
    """An independent copy of this run's first disk read of *path*, else ``None``.

    No filesystem call: a caller that needs the bytes the run started with (for
    example after the command staged a change) reuses the read the pipeline made.
    """
    with _MEMO_LOCK:
        held = _RUN_START.get(Path(os.path.abspath(path)))
    return None if held is None else pickle.loads(held)  # noqa: S301 -- this process's own read


def forget_lockfile_read(path: Path) -> None:
    """Forget the read remembered for *path*: APM just wrote, removed or restored it."""
    with _MEMO_LOCK:
        _MEMO.pop(Path(os.path.abspath(path)), None)
        _RUN_START.pop(Path(os.path.abspath(path)), None)


def clear_lockfile_read_memo() -> None:
    """Forget every remembered read (a new run starts from disk)."""
    with _MEMO_LOCK:
        _MEMO.clear()
        _RUN_START.clear()
