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
from collections.abc import Callable
from pathlib import Path

_NAMED = "overlay-state-unreadable"
_READS = "overlay-state-reads"


class OverlayStateUnreadable(Exception):
    """This clone's overlay state file exists but cannot be read or parsed."""

    def __init__(self, path: Path, reason: str, *, remedy: str = "") -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason
        self.remedy = remedy


def _aside_name(path: Path) -> str:
    """A name beside *path* that nothing holds yet: ``<path>.bak-<local time>``, then
    ``-2``, ``-3`` and so on, so the move never replaces an earlier copy."""
    from datetime import datetime

    stem = f"{os.fspath(path)}.bak-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    name, count = stem, 1
    while _taken(name):
        count += 1
        name = f"{stem}-{count}"
    return name


def _taken(name: str) -> bool:
    try:
        os.lstat(name)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # cannot be examined: never offered as the target
    return True


def unreadable_remedy(error: OverlayStateUnreadable) -> str:
    """The fix for *error*: its own (a moved worktree's git repair), else move the
    record aside, so the next run starts a new one."""
    if error.remedy:
        return error.remedy
    shown = shlex.quote(os.fspath(error.path))
    return f"move it aside with `mv {shown} {shlex.quote(_aside_name(error.path))}`, then rerun"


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
    error: OverlayStateUnreadable, warn: Callable[[str], None] | None = _warning
) -> None:
    """Name *error* once per command through *warn* (``None``: the caller shows it).

    Once named, a read of the same file in this command sees no state; a write still
    refuses, so the file keeps its bytes.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_NAMED)
    key = os.fspath(error.path)
    if memo is not None:
        if key in memo:
            return
        memo[key] = True
    if warn is not None:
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
    return data, raw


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
        return {} if path is None else _remembered_state(path)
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


def _remembered_state(path: Path) -> dict:
    """The state at *path*, read once per command while its bytes stay put (#6840: the
    pull-risk warning reuses the receipt the overlay already read, 0 extra reads).

    The memo is keyed by the file's stat token (a write replaces the file, so it misses);
    an absent file is answered by the stat alone. Each caller gets its own copy.
    """
    import copy

    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_READS)
    if memo is None:
        return load_state(path)[0]
    try:
        status = os.stat(path)
    except FileNotFoundError:
        return {}
    except OSError:
        return load_state(path)[0]
    token = (status.st_ino, status.st_size, status.st_mtime_ns)
    cached = memo.get(os.fspath(path))
    if cached is None or cached[0] != token:
        cached = (token, load_state(path)[0])
        memo[os.fspath(path)] = cached
    return copy.deepcopy(cached[1])
