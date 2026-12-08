"""Cross-platform shard locking and atomic landing primitives.

Provides per-shard file locks (via ``filelock``) and an atomic
stage-then-rename landing protocol that ensures cache shards are
never visible in a partially-populated state.

Atomic landing protocol
-----------------------
1. Stage content into ``<shard>.inc.<8hex>/``
2. Acquire shard ``.lock`` file (filelock)
3. Re-check final path does not exist (TOCTOU defense)
4. ``os.replace()`` staged dir -> final shard path (atomic on same FS)
5. Release lock
6. On cache init, clean up any stale ``*.inc.*`` / ``*.incomplete.*`` siblings

Design notes
------------
- One lock file per shard (not a global lock) for maximum concurrency.
- Stale incomplete dirs are cleaned up lazily on next cache access.
- On Windows, ``os.replace`` requires both paths on the same volume;
  staging into the same parent directory guarantees this.
"""

from __future__ import annotations

import errno
import logging
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from filelock import FileLock

_log = logging.getLogger(__name__)

# Default lock timeout (seconds). If another process holds the shard lock
# for longer than this, we assume it crashed and proceed.
DEFAULT_LOCK_TIMEOUT: float = 120.0


class CacheLockError(RuntimeError):
    """A cache lock path that APM refuses to lock through (a link planted there)."""


def _refusal(lock_path: str) -> CacheLockError:
    return CacheLockError(
        f"Refusing to lock through a link at the cache lock path {lock_path}. "
        "APM never creates one: remove the link, then retry."
    )


_shard_lock_type: type | None = None


def _shard_lock_class() -> type:
    """A ``FileLock`` that refuses a link at its path before locking through it."""
    global _shard_lock_type
    if _shard_lock_type is None:
        from filelock import FileLock

        class _ShardLock(FileLock):  # type: ignore[misc, valid-type]
            def acquire(self, *args, **kwargs):
                # Windows filelock waits out a reparse point until its timeout;
                # POSIX refuses it with ELOOP. Both become one refusal here.
                if os.path.islink(self.lock_file):
                    raise _refusal(self.lock_file)
                try:
                    return super().acquire(*args, **kwargs)
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise _refusal(self.lock_file) from exc
                    raise

        _shard_lock_type = _ShardLock
    return _shard_lock_type


def shard_lock(shard_dir: Path, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> FileLock:
    """Return a :class:`FileLock` for the given shard directory.

    The lock file is placed adjacent to (not inside) the shard directory
    so it can be acquired before the shard exists.

    Args:
        shard_dir: Path to the shard directory to protect.
        timeout: Maximum seconds to wait for lock acquisition.

    Returns:
        A :class:`FileLock` instance (not yet acquired).

    Exclusion comes from the OS lock on the open handle, never from the
    lock file's existence. The file outlives its release on every platform
    (POSIX filelock never removes it; on Windows APM asks it to keep the
    file), so the cache sees one lock-file lifetime whatever filelock
    version is installed. Only Windows passes the flag: on POSIX it would
    also turn off filelock's fallback for filesystems without ``flock``.
    A link planted at the lock path is refused with :class:`CacheLockError`
    instead of being locked through. filelock is imported on first use, not
    at module load, so commands that never take a cache lock (``apm list``)
    do not import it.
    """
    lock_class = _shard_lock_class()
    lock_path = shard_dir.with_suffix(".lock")
    if sys.platform == "win32":
        return lock_class(str(lock_path), timeout=timeout, preserve_lock_file=True)
    return lock_class(str(lock_path), timeout=timeout)


def stage_path(final_path: Path) -> Path:
    """Return a staging directory path adjacent to *final_path*.

    Format: ``<final_path>.inc.<8hex>``

    The staging dir lives in the same parent as the final path to
    guarantee ``os.replace`` atomicity (same filesystem). The suffix
    is short on purpose: deeply nested cache paths
    (``checkouts_v1/<shard>/<sha>/<variant>/...``) can collide with
    Windows MAX_PATH (260 chars), and git's sparse-checkout config
    writes don't always honor ``core.longpaths=true`` for files
    under ``.git/`` (worktree config probe fails before the flag is
    applied). Eight hex chars of high-resolution time keep collision
    risk negligible (~ns granularity) while saving ~20 chars vs the
    earlier ``.incomplete.<pid>.<monotonic_ns>`` scheme.
    """
    # 64-bit monotonic_ns -> 16 hex; take the low 8 nibbles which
    # rotate every ~4 seconds at ns granularity, far below the
    # lifetime of any one staging dir. PID is unnecessary because
    # the shard lock serialises stagers within a parent dir.
    suffix = f"{time.monotonic_ns() & 0xFFFFFFFF:08x}"
    return final_path.with_name(f"{final_path.name}.inc.{suffix}")


def atomic_land(staged: Path, final: Path, lock: FileLock) -> bool:
    """Atomically move *staged* to *final* under *lock*.

    Protocol:
    1. Acquire the file lock.
    2. Re-check that *final* does not already exist (TOCTOU defense).
    3. ``os.replace(staged, final)`` -- atomic on same filesystem.
    4. Release lock.

    If *final* already exists when the lock is acquired (another process
    won the race), the staged directory is removed and ``False`` is
    returned.

    Args:
        staged: Staging directory with fully-populated content.
        final: Target shard path.
        lock: Per-shard :class:`FileLock` instance.

    Returns:
        ``True`` if the landing succeeded, ``False`` if another process
        already populated *final*.

    Raises:
        filelock.Timeout: If the lock cannot be acquired within its
            configured timeout.
    """
    from filelock import Timeout

    from apm_cli.utils.realpath_win import release_held

    release_held(final)  # a held directory would block this replace on Windows
    try:
        with lock:
            if final.exists():
                # Another process won the race -- discard our staged copy.
                _safe_rmtree_staged(staged)
                return False
            os.replace(str(staged), str(final))
            return True
    except Timeout:
        _log.warning(
            "[!] Timed out waiting for shard lock: %s",
            lock.lock_file,
        )
        _safe_rmtree_staged(staged)
        raise


def cleanup_incomplete(parent: Path) -> int:
    """Remove stale staging directories under *parent*.

    Called during cache initialization to recover from interrupted
    operations (e.g. kill -9 during a clone). Matches both the
    current ``.inc.<8hex>`` marker and the legacy
    ``.incomplete.<pid>.<ns>`` marker so caches written by earlier
    APM versions are still cleaned up after upgrade.

    Returns:
        Number of stale directories removed.
    """
    if not parent.is_dir():
        return 0

    removed = 0
    try:
        for entry in os.scandir(str(parent)):
            if entry.is_dir(follow_symlinks=False) and (
                ".inc." in entry.name or ".incomplete." in entry.name
            ):
                _safe_rmtree_staged(Path(entry.path))
                removed += 1
    except OSError as exc:
        _log.debug("Error scanning for incomplete shards in %s: %s", parent, exc)
    return removed


def _safe_rmtree_staged(path: Path) -> None:
    """Remove a staging directory without following symlinks.

    Uses the symlink-safe rmtree from file_ops if available, otherwise
    falls back to shutil with onerror for read-only files.
    """
    if not path.exists() and not path.is_symlink():
        return
    try:
        from ..utils.file_ops import robust_rmtree

        robust_rmtree(path, ignore_errors=True)
    except Exception:
        import shutil

        shutil.rmtree(str(path), ignore_errors=True)
