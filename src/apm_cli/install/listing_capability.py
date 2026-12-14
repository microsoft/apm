"""Whether a device keys a directory listing by its stat tuple (#5838 L3, AUD D3/D4).

A settled directory's listing is keyed by (dev, ino, mode, mtime_ns, ctime_ns)
only on a device that proves, at record time, that creating and deleting an
entry moves both the directory's mtime and ctime (the git untracked-cache
capability check), and only on a local filesystem of a closed list. Anything
else, or any doubt, keeps name lists.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from pathlib import Path

# Kernel file times advance in coarse ticks (a few ms): the probe's steps are spaced
# past one, so an unmoved time means the filesystem does not move it.
_TICK_S = 0.015

# AUD D4: local filesystems whose directory times follow POSIX on create/delete.
# No ntfs/refs: every Windows listing keeps its names (#6181 b'); adding them reopens T4.
LISTING_FILESYSTEMS = frozenset({"ext4", "xfs", "btrfs", "apfs", "hfs", "tmpfs", "zfs"})


def fs_type(path: str) -> str | None:
    """The filesystem type of *path* (statfs), or None when it cannot be read."""
    try:
        if sys.platform.startswith("linux"):
            return _linux_fs_type(os.path.realpath(path))
        if sys.platform == "darwin":
            return _darwin_fs_type(path)
    except (OSError, ValueError):
        return None
    return None


def _linux_fs_type(path: str) -> str | None:
    best, kind = "", None
    with open("/proc/self/mounts", encoding="utf-8") as mounts:
        for line in mounts:
            fields = line.split()
            if len(fields) < 3:
                continue
            point = _unescape_mount(fields[1])
            inside = path == point or path.startswith(point.rstrip("/") + "/")
            if inside and len(point) >= len(best):
                best, kind = point, fields[2]
    return kind


def _unescape_mount(field: str) -> str:
    """A /proc/self/mounts path field: the kernel writes space, tab, newline and
    backslash as \\ooo octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def _darwin_fs_type(path: str) -> str | None:
    import ctypes
    import ctypes.util

    class _Statfs(ctypes.Structure):
        _fields_ = (
            ("f_bsize", ctypes.c_uint32),
            ("f_iosize", ctypes.c_int32),
            ("f_blocks", ctypes.c_uint64),
            ("f_bfree", ctypes.c_uint64),
            ("f_bavail", ctypes.c_uint64),
            ("f_files", ctypes.c_uint64),
            ("f_ffree", ctypes.c_uint64),
            ("f_fsid", ctypes.c_int32 * 2),
            ("f_owner", ctypes.c_uint32),
            ("f_type", ctypes.c_uint32),
            ("f_flags", ctypes.c_uint32),
            ("f_fssubtype", ctypes.c_uint32),
            ("f_fstypename", ctypes.c_char * 16),
            ("f_mntonname", ctypes.c_char * 1024),
            ("f_mntfromname", ctypes.c_char * 1024),
            ("f_reserved", ctypes.c_uint32 * 8),
        )

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    statfs = libc.statfs
    statfs.argtypes = (ctypes.c_char_p, ctypes.POINTER(_Statfs))
    result = _Statfs()
    if statfs(os.fsencode(path), ctypes.byref(result)) != 0:
        return None
    return result.f_fstypename.decode("ascii", "replace")


def probe_device(scratch: Path, *, filesystems: frozenset[str] = LISTING_FILESYSTEMS) -> int | None:
    """The st_dev of *scratch* when creating and deleting an entry there moves both
    its mtime and ctime; None otherwise (AUD D3). *scratch* is APM-owned."""
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = scratch / f".listing-probe-{os.getpid()}"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        before = os.lstat(scratch)
        if not stat.S_ISDIR(before.st_mode):
            return None  # a link or anything else in place of the scratch directory
        time.sleep(_TICK_S)  # past the kernel's coarse timestamp tick
        # A new entry only, never through a link: what is already there (EEXIST, ELOOP)
        # is left untouched and proves nothing.
        os.close(os.open(entry, flags, 0o600))
    except OSError:
        return None
    try:
        created = os.lstat(scratch)
        time.sleep(_TICK_S)
        entry.unlink()
        deleted = os.lstat(scratch)
    except OSError:
        entry.unlink(missing_ok=True)
        return None
    moved = all(
        (after.st_mtime_ns != prior.st_mtime_ns and after.st_ctime_ns != prior.st_ctime_ns)
        for prior, after in ((before, created), (created, deleted))
    )
    if not moved or fs_type(str(scratch)) not in filesystems:
        return None
    return before.st_dev
