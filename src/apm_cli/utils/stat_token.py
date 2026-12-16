"""The stat token of a file and the racy-tick rule that decides when it may be trusted.

A token is ``(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)``. An unchanged
token says the file is the one whose bytes were verified only when it was last
written a full racy window before that verification: inside the window a coarse
timestamp filesystem lets a same-size edit keep the whole token. ``ctime`` counts
too, since copy2 and ``os.utime`` restore an old ``mtime`` while ``ctime`` moves.
This is the one owner of that rule; a caller never compares timestamps itself.
"""

from __future__ import annotations

import os

RACY_NS = 2_000_000_000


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


def platform_ctime_is_change_time() -> bool:
    """Whether ``st_ctime`` moves on every change here. Not on Windows, where it is the
    creation time: an in-place edit with its mtime restored keeps the whole token."""
    return os.name != "nt"


def trusted(
    stamp: tuple[int, ...], verified_at: int, *, ctime_is_change_time: bool | None = None
) -> bool:
    """Whether bytes verified at *verified_at* (``time.time_ns()`` taken before they
    were read) still describe a file showing *stamp*: written a full window earlier,
    where ctime moves on every change (otherwise the caller hashes).

    *ctime_is_change_time* defaults to :func:`platform_ctime_is_change_time`; a caller
    states it to judge another platform's rule.
    """
    if ctime_is_change_time is None:
        ctime_is_change_time = platform_ctime_is_change_time()
    racy = len(stamp) != 5 or written_at(stamp) > verified_at - RACY_NS
    return ctime_is_change_time and not racy
