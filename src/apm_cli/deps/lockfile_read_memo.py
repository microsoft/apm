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

from ..core.invocation_memo import invocation_memo

_T = TypeVar("_T")
_MEMO: dict[Path, tuple[tuple, bytes]] = {}
# The first disk read of each path in this command: the bytes it started with.
# It lives in the invocation memo, so it never outlives the command, and no
# write, flush or memo reset inside the command replaces it.
_RUN_START = "lockfile_run_start"
# Paths APM wrote, removed or restored during this command.
_WRITTEN = "lockfile_written"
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
    key = Path(os.path.abspath(path))
    with _MEMO_LOCK:
        held = _MEMO.get(key)
    if held is None or not _same(held[0], version):
        return None
    _note_run_start(key, kind, held[1])  # a cached first read still starts the command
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
    _note_run_start(key, kind, snapshot)
    return lock


def _note_run_start(key: Path, kind: str, snapshot: bytes) -> None:
    """Keep the command's first disk read of *key*, whether parsed now or recalled."""
    if kind == "disk" and (run_start := invocation_memo(_RUN_START)) is not None:
        run_start.setdefault(key, snapshot)


def run_start_read(path: Path):
    """An independent copy of this command's first disk read of *path*, else ``None``.

    No filesystem call: a caller that needs the bytes the command started with
    (for example after it staged a change) reuses the read the pipeline made.
    Outside a command there is no such read.
    """
    run_start = invocation_memo(_RUN_START)
    held = None if run_start is None else run_start.get(Path(os.path.abspath(path)))
    return None if held is None else pickle.loads(held)  # noqa: S301 -- this process's own read


def written_this_command(path: Path) -> bool:
    """Whether APM wrote, removed or restored *path* during this command."""
    written = invocation_memo(_WRITTEN)
    return written is not None and Path(os.path.abspath(path)) in written


def forget_lockfile_read(path: Path) -> None:
    """Forget the read remembered for *path*: APM just wrote, removed or restored it.

    The command's run-start read is kept: it is still the bytes the command began with.
    """
    key = Path(os.path.abspath(path))
    with _MEMO_LOCK:
        _MEMO.pop(key, None)
    if (written := invocation_memo(_WRITTEN)) is not None:
        written[key] = True


def clear_lockfile_read_memo() -> None:
    """Forget every remembered read (a new run starts from disk); run-start reads stay."""
    with _MEMO_LOCK:
        _MEMO.clear()
