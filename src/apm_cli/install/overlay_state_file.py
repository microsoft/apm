"""The bytes of this clone's one overlay state file (#5955, #6608): read strictly.

Only an absent file reads as no state. One that exists but cannot be read (a link,
FIFO, device or permission error) or parsed raises :class:`OverlayStateUnreadable`
with its path. A write starts from that same read, so it never replaces bytes it
could not parse: the receipt, saved choice and hints in it are never dropped.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from collections.abc import Callable
from pathlib import Path

_NAMED = "overlay-state-unreadable"


class OverlayStateUnreadable(Exception):
    """This clone's overlay state file exists but cannot be read or parsed."""

    def __init__(self, path: Path, reason: str, *, remedy: str = "") -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason
        self.remedy = remedy


_ASIDE_ATTEMPTS = 100


def _aside_name(path: Path) -> str | None:
    """The first name beside *path* that nothing holds yet: ``<path>.bak``, then
    ``.bak-2``, ``.bak-3`` and so on, so the move never replaces an earlier copy.
    Never the clock: the same world prints the same remedy (#6628). Bounded: after
    100 taken names, or a name that cannot be examined (a file where a folder
    should be, an unsearchable folder), there is no safe name: ``None``."""
    stem = f"{os.fspath(path)}.bak"
    for count in range(1, _ASIDE_ATTEMPTS + 1):
        name = stem if count == 1 else f"{stem}-{count}"
        try:
            os.lstat(name)
        except FileNotFoundError:
            return name
        except OSError:
            return None
    return None


def _obstruction(path: Path) -> Path:
    """What to move aside: *path*, or the nearest existing parent that is not a folder
    (a file where ``.git/apm`` should be), since a child of a file cannot be moved."""
    for parent in path.parents:
        try:
            if not stat.S_ISDIR(os.lstat(parent).st_mode):
                return parent
        except FileNotFoundError:
            continue
        except OSError:
            return path
        return path
    return path


def _examinable(path: Path) -> bool:
    """Whether the folder holding *path* can be searched (a name beside it probed)."""
    try:
        os.lstat(f"{os.fspath(path)}.bak")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def unreadable_remedy(error: OverlayStateUnreadable) -> str:
    """The fix for *error*: its own (a moved worktree's git repair), else move the
    record aside, so the next run starts a new one; an unsearchable folder is
    repaired first (#6865 overlay_state_file:59)."""
    if error.remedy:
        return error.remedy
    target = _obstruction(error.path)
    shown = shlex.quote(os.fspath(target))
    aside = _aside_name(target)
    if aside is None and not _examinable(target):  # #6865 overlay_state_file:59
        folder = shlex.quote(os.fspath(target.parent))
        return f"APM cannot examine {folder}: restore your access with `chmod u+rwx {folder}`, then rerun"
    if aside is None:  # nothing beside it can be checked: no command is offered
        return f"move {shown} out of the way (APM found no free name beside it), then rerun"
    return f"move it aside with `mv {shown} {shlex.quote(aside)}`, then rerun"


def unreadable_line(error: OverlayStateUnreadable) -> str:
    """The one line naming *error*: the record, that it is ignored, and the fix."""
    return (
        f"Ignoring this clone's personal harness record {error.path} ({error.reason}): "
        f"APM writes no personal file until it can read it; {unreadable_remedy(error)}."
    )


def _warning(line: str) -> None:
    from apm_cli.utils.console import _rich_warning

    _rich_warning(line, symbol="warning")


def name_unreadable(
    error: OverlayStateUnreadable,
    warn: Callable[[str], None] | None = _warning,
    *,
    shown: bool = True,
) -> None:
    """Name *error* once per command through *warn* (``None``: the caller shows it).

    Once named, a read of the same file in this command sees no state; a write still
    refuses, so the file keeps its bytes. A silent preview (*shown* False) only holds
    the reads: the first caller that does show it still prints the line once.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_NAMED)
    key = os.fspath(error.path)
    if memo is not None:
        if memo.get(key) is True:
            return
        memo[key] = shown or memo.get(key, False)
    if warn is not None and shown:
        warn(unreadable_line(error))


def _named(path: Path) -> bool:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_NAMED)
    return memo is not None and os.fspath(path) in memo


def load_state(path: Path) -> tuple[dict, bytes | None]:
    """The sections of the state file at *path* and its raw bytes, in one read.

    ``({}, None)`` only when the file is absent; anything else that cannot be read
    or parsed raises :class:`OverlayStateUnreadable`.
    """
    from apm_cli.utils.path_security import read_regular_file

    try:
        # Only a regular file: a FIFO or device there never blocks audit or install.
        raw = read_regular_file(path)  # sealed-source-exempt: APM's overlay state file
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as error:
        reason = getattr(error, "strerror", None) or str(error)
        raise OverlayStateUnreadable(path, reason) from error
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise OverlayStateUnreadable(path, "not UTF-8 text") from error
    except ValueError as error:
        raise OverlayStateUnreadable(path, "not valid JSON") from error
    if not isinstance(data, dict):
        raise OverlayStateUnreadable(path, "not a JSON object")
    for section, shape in _SECTION_SHAPES.items():
        if section in data and not isinstance(data[section], shape):
            raise OverlayStateUnreadable(path, f"its {section!r} section is not a JSON array")
    if not _receipt_rows_well_formed(data.get("receipt")):
        # A row read as none would drop its claim on the next write (Copilot on #6934).
        raise OverlayStateUnreadable(path, "a receipt row is malformed")
    return data, raw


# Sections whose readers iterate them: any other shape is an unreadable record, named
# once and kept, never a TypeError after the install commits (#6616).
_SECTION_SHAPES = {"rendered": list}


def _receipt_rows_well_formed(receipt: object) -> bool:
    """Whether every receipt row the decoder reads (its files and each usable orphan, one a
    displaced project left with a path) has the type each field needs."""
    if not isinstance(receipt, dict):
        return True  # no receipt: the readers treat it as none
    files = receipt.get("files")
    if isinstance(files, dict) and not all(
        isinstance(row, dict) and _row_well_formed(row) for row in files.values()
    ):
        return False
    if files and not isinstance(receipt.get("roots"), dict):
        return False  # rows with no identity map read as none (Copilot on #6934)
    orphans = receipt.get("orphans")
    usable = [
        orphan
        for orphan in (orphans if isinstance(orphans, list) else ())
        if isinstance(orphan, dict) and isinstance(orphan.get("path"), str)
    ]
    return all(_row_well_formed(orphan) for orphan in usable)


def _row_well_formed(row: dict) -> bool:
    """Every field the receipt decoder reads has its type: absent optional fields aside."""

    def ints(value: object) -> bool:
        return isinstance(value, list) and all(
            isinstance(part, int) and not isinstance(part, bool) for part in value
        )

    return (
        # A present root identity is (dev, ino) plus each git dir's (dev, ino); a legacy
        # row has none and is matched by offset.
        ("root" not in row or _identity_well_formed(row["root"]))
        and isinstance(row.get("harness"), str)
        and isinstance(row.get("sha256"), str)
        and isinstance(row.get("owner", ""), str)
        and isinstance(row.get("project", "."), str)
        and isinstance(row.get("shared", []), list)
        and all(isinstance(name, str) for name in row.get("shared", []))
        and ints(row.get("stamp", []))
        and isinstance(row.get("verified_at", 0), int)
        and not isinstance(row.get("verified_at", 0), bool)
    )


def _identity_well_formed(value: object) -> bool:
    """A root identity as _root_identity writes it: a non-empty list of ints or int lists."""

    def number(part: object) -> bool:
        return isinstance(part, int) and not isinstance(part, bool)

    return (
        isinstance(value, list)
        and bool(value)
        and all(
            number(part) or (isinstance(part, list) and all(number(sub) for sub in part))
            for part in value
        )
    )


def unreadable_state(project_root: Path) -> OverlayStateUnreadable | None:
    """Why this clone's state file cannot be read or reached (a link on its path), else
    ``None`` (also outside git)."""
    from apm_cli.install.overlay_state import state_path

    try:
        if (path := state_path(project_root)) is not None:
            load_state(path)
    except OverlayStateUnreadable as error:
        return error
    return None


def _read_state(project_root: Path) -> dict:
    """This clone's state sections; ``{}`` outside git or when the file is absent.

    An unreadable file raises :class:`OverlayStateUnreadable`, unless this command
    already named it once (:func:`name_unreadable`) and so writes nothing personal.
    """
    from apm_cli.install.overlay_state import state_path

    try:
        path = state_path(project_root)
        return {} if path is None else load_state(path)[0]
    except OverlayStateUnreadable as error:
        if _named(error.path):
            return {}
        raise


def _write_state(project_root: Path, key: str, value: object) -> Path | None:
    """Set one section of the state file, keeping the others; ``None`` outside git.

    Written only when its bytes change, and never created just to hold nothing
    (an empty receipt or hint list), so a converged install writes no state (I2).
    The bytes compared are the bytes parsed: a file that cannot be read or parsed
    raises :class:`OverlayStateUnreadable` and is never written over.
    """
    from apm_cli.install.overlay_state import state_path
    from apm_cli.utils.atomic_io import atomic_write_text

    path = state_path(project_root)
    if path is None:
        return None
    state, raw = load_state(path)
    empty = not (value.get("files") if isinstance(value, dict) else value)
    if key not in state and empty and key != "choice":
        return path if raw is not None else None
    state["version"] = 1
    state[key] = value
    text = json.dumps(state, indent=2, sort_keys=True) + "\n"
    if raw is not None and raw.decode("utf-8") == text:
        return path
    state_path(project_root, create=True)
    atomic_write_text(path, text)
    return path
