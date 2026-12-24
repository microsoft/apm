"""The stat token of a file and the racy-tick rule that decides when it may be trusted.

A token is ``(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)``. An unchanged
token says the file is the one whose bytes were verified only when it was last
written a full racy window before that verification: inside the window a coarse
timestamp filesystem lets a same-size edit keep the whole token. ``ctime`` counts
too, since copy2 and ``os.utime`` restore an old ``mtime`` while ``ctime`` moves.
The window follows the filesystem's timestamp grain, read from the token's own
``ctime`` (user space cannot set it): sub-millisecond digits mean a fine-grained
filesystem, whose ticks are kernel clock ticks, so a short window holds; a
coarse one (FAT, HFS+, exFAT) keeps the full window. Any trust needs a
filesystem this host's clock stamps (:func:`clock_is_host`): a network server
stamps with its own clock, and a skew can make a fresh write look old by any
amount, so on network filesystems every read is hashed.
This is the one owner of that rule; a caller never compares timestamps itself.
"""

from __future__ import annotations

import os
import sys

RACY_NS = 2_000_000_000
# Ten times the coarsest kernel clock tick (HZ=100), far under a process start.
FINE_RACY_NS = 100_000_000
_FINE_GRAIN_NS = 1_000_000
# Linux statfs f_type of filesystems the kernel stamps with this host's clock.
_HOST_CLOCK_FS = frozenset(
    {
        0xEF53,  # ext2, ext3, ext4
        0x58465342,  # xfs
        0x9123683E,  # btrfs
        0x01021994,  # tmpfs
        0x794C7630,  # overlay
        0x2FC12FC1,  # zfs
        0xF2F52010,  # f2fs
    }
)
_MNT_LOCAL = 0x00001000  # macOS statfs f_flags


def stamp_of(status: os.stat_result) -> tuple[int, int, int, int, int]:
    """The token of one ``stat`` or ``lstat`` result."""
    return (
        status.st_dev,
        status.st_ino,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


def written_at(stamp: tuple[int, ...]) -> int:
    """The later of the token's mtime and ctime."""
    return max(stamp[3], stamp[4])


def racy_window_ns(stamp: tuple[int, ...], *, host_clock: bool = False) -> int:
    """The racy window for *stamp*'s filesystem: short where *host_clock* holds and
    its ``ctime`` carries sub-millisecond digits, the full window otherwise (a
    fine-grained ctime that happens to land on a whole millisecond only costs a
    hash)."""
    return FINE_RACY_NS if host_clock and stamp[4] % _FINE_GRAIN_NS else RACY_NS


def clock_is_host(path: str | os.PathLike) -> bool:
    """Whether this host's clock stamps the filesystem holding *path*: an allowlist
    of local filesystems (Linux ``statfs`` type, macOS ``MNT_LOCAL``). Anything
    else, Windows included, or any failure to tell, is False and keeps the full window."""
    return os.name != "nt" and filesystem_is_local(path)


def filesystem_is_local(path: str | os.PathLike) -> bool:
    """Whether *path*'s filesystem is this host's own, so its clock stamps it: the
    POSIX allowlist above, or a fixed or RAM drive on Windows (never a network,
    removable or UNC one). Any failure to tell is False."""
    if os.name == "nt":
        return _windows_local_drive(path)
    if sys.platform.startswith("linux"):
        offset, size, local = 0, _c_long_size(), _HOST_CLOCK_FS.__contains__
    elif sys.platform == "darwin":
        offset, size, local = 64, 4, lambda flags: bool(flags & _MNT_LOCAL)
    else:
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        try:
            statfs = libc["statfs$INODE64"]  # x86_64 macOS: the 64-bit inode layout
        except AttributeError:
            statfs = libc.statfs
        buffer = ctypes.create_string_buffer(4096)
        if statfs(os.fsencode(os.fspath(path)), buffer) != 0:
            return False
    except (AttributeError, OSError, TypeError, ValueError):
        return False
    return local(int.from_bytes(buffer.raw[offset : offset + size], sys.byteorder))


def _windows_local_drive(path: str | os.PathLike) -> bool:
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(os.fspath(path)))[0] + "\\"
        # DRIVE_FIXED (3) or DRIVE_RAMDISK (6).
        return ctypes.windll.kernel32.GetDriveTypeW(root) in (3, 6)
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def _c_long_size() -> int:
    import ctypes

    return ctypes.sizeof(ctypes.c_long)


def platform_ctime_is_change_time() -> bool:
    """Whether ``st_ctime`` moves on every change here. Not on Windows, where it is the
    creation time: an in-place edit with its mtime restored keeps the whole token."""
    return os.name != "nt"


def trusted(
    stamp: tuple[int, ...],
    verified_at: int,
    *,
    ctime_is_change_time: bool | None = None,
    host_clock: bool = False,
) -> bool:
    """Whether bytes verified at *verified_at* (``time.time_ns()`` taken before they
    were read) still describe a file showing *stamp*: written a full
    :func:`racy_window_ns` earlier, where ctime moves on every change (otherwise
    the caller hashes). *host_clock* is the caller's :func:`clock_is_host` for the
    file's filesystem; left False, nothing is trusted: a server that stamps with
    its own clock can make a fresh write look old by any skew, so every read hashes.

    *ctime_is_change_time* defaults to :func:`platform_ctime_is_change_time`; a caller
    states it to judge another platform's rule.
    """
    if ctime_is_change_time is None:
        ctime_is_change_time = platform_ctime_is_change_time()
    window = racy_window_ns(stamp, host_clock=host_clock) if len(stamp) == 5 else RACY_NS
    racy = len(stamp) != 5 or written_at(stamp) > verified_at - window
    return host_clock and ctime_is_change_time and not racy


_HOST_CLOCK_BY_DEVICE: dict[int, bool] = {}


def host_clock_of(path: str | os.PathLike, status: os.stat_result) -> bool:
    """:func:`clock_is_host` for the filesystem holding *path*, one statfs per device
    per process (a CLI command is one process)."""
    device = status.st_dev
    if device not in _HOST_CLOCK_BY_DEVICE:
        _HOST_CLOCK_BY_DEVICE[device] = clock_is_host(path)
    return _HOST_CLOCK_BY_DEVICE[device]


def host_clock_known(device: int) -> bool:
    """What :func:`host_clock_of` already learned for *device* this process, else False
    (no statfs: a caller without a path never trusts an unexamined filesystem)."""
    return _HOST_CLOCK_BY_DEVICE.get(device, False)


def token_proves(path: str | os.PathLike, status: os.stat_result, stamp, verified_at: int) -> bool:
    """Whether *status* (``lstat`` of *path*) shows *stamp* unchanged and aged on a
    filesystem this host's clock stamps: the bytes verified at *verified_at* still hold."""
    if stamp_of(status) != tuple(stamp):
        return False
    return trusted(stamp, verified_at, host_clock=host_clock_of(path, status))


def token_upgrades(stamp: tuple[int, ...], earlier: int, later: int) -> bool:
    """Whether a racy verification at *earlier* gives way to an aged one at *later*, judged
    with what this process already learned of *stamp*'s filesystem clock (no statfs)."""
    host = bool(stamp) and host_clock_known(stamp[0])
    return not trusted(stamp, earlier, host_clock=host) and trusted(stamp, later, host_clock=host)
