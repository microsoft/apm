"""The advice lines an ``unmanaged-files`` report prints (#7084, #7091, #7100).

One owner for the next-action line after the flagged files and for the notes
that explain why a parent policy still checks a file a child policy narrowed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.remediation import UNMANAGED_FILE_TRACK

if TYPE_CHECKING:
    from .unmanaged_scan import FloorFindings

# Appended once to a non-empty unmanaged-files report so a flagged file is
# self-resolving: the reader learns how to track it or how to suppress it.
_TRACK_UNMANAGED = f"Next: {UNMANAGED_FILE_TRACK.clause()}"
_UNMANAGED_NEXT_ACTION = (
    f"{_TRACK_UNMANAGED}, or add a glob to unmanaged_files.exclude to suppress it."
)


# When a parent floor flags an entry, a child's exclude cannot suppress it (#7084), so
# the hint points at the exclude that does (#7091).
_UNMANAGED_CHAIN_NEXT_ACTION = (
    f"Next: {UNMANAGED_FILE_TRACK.clause()}, or add a glob to unmanaged_files.exclude "
    "of the parent policy that checks it{named} to suppress it; a child policy's "
    "exclude only narrows its own check."
)

DIRECTORIES_FLOOR_NOTE = (
    "A parent policy also checks directories outside the child policy's "
    "unmanaged_files.directories."
)
EXCLUDE_FLOOR_NOTE = (
    "A parent policy still checks files a child policy's unmanaged_files.exclude lists: "
    "an exclusion only narrows its own policy. Move it into the parent policy to apply it."
)


def _unmanaged_chain_next_action(origins: list[str | None]) -> str:
    """The next-action for an entry a parent floor flags, naming that policy's file when
    every flagging floor's is known (never a guessed one)."""
    named = f" ({' and '.join(dict.fromkeys(origins))})" if all(origins) else ""
    return _UNMANAGED_CHAIN_NEXT_ACTION.format(named=named)


def unmanaged_next_action(
    floors: FloorFindings, floor_only: dict[str, str], excluded: set[str], narrowed_dirs: bool
) -> str:
    """The one next-action line of a non-empty report.

    A floor a child exclude skipped keeps the parent-exclude line (#7091); only a
    chain that merely narrowed its directories gets the track-only line (#7100).
    """
    if narrowed_dirs and excluded.isdisjoint(floor_only):
        return f"{_TRACK_UNMANAGED}."
    by_floor = [floors.origins.get(key) for key in [*floor_only, *(r for r, _ in floors.refused)]]
    return _unmanaged_chain_next_action(by_floor) if by_floor else _UNMANAGED_NEXT_ACTION
