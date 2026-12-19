"""A journal store a failed recovery kept: one decision and one named line (#6470).

A recovery that cannot put every path back keeps its deploy journal store
(``install/deploy_snapshot.py``): it writes the ``RETAINED`` marker inside it and
renames it ``retained-*``; a failed rename leaves the marker in a ``deploy-*``
store. Such a store holds the only copies of what that recovery could not restore.
APM never replays, moves, changes or deletes it, on any run. Each command that
reads the journal store names every kept store in one ``[!]`` line per command,
with the manual next step: no command clears a kept store. Replay names it
(``install/transaction.py``); a reader whose gate reads the journal does too.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

RETAINED_PREFIX = "retained-"
RETAINED_MARKER = "RETAINED"
NOTICE = "Retained install journal"
_LISTED = 3  # more stores than this are counted, with only the first named
_NAMED = "apm.retained_journal_named"  # root click context key: one line per command


def is_retained(store: Path, *, strict: bool = False) -> bool:
    """Whether *store* is a kept store: renamed ``retained-*``, or marked before a failed rename.

    *strict*: a marker that cannot be probed (``EACCES``, I/O) raises ``OSError`` rather
    than reading as absent, for a reader that keeps an unsearchable store as evidence (#6649).
    """
    if store.name.startswith(RETAINED_PREFIX):
        return True
    if strict:
        from apm_cli.utils.path_security import status_or_none

        return status_or_none(store / RETAINED_MARKER) is not None
    return os.path.lexists(store / RETAINED_MARKER)


def retained_stores(snapshots: Path) -> tuple[Path, ...]:
    """Every kept store under *snapshots*, sorted: one scandir, plus one stat per ``deploy-*``."""
    try:
        with os.scandir(snapshots) as entries:
            names = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
    except OSError:
        return ()
    stores = (snapshots / name for name in names if name.startswith((RETAINED_PREFIX, "deploy-")))
    return tuple(store for store in stores if is_retained(store))


def retained_notice(stores: Sequence[Path]) -> str | None:
    """The one line naming *stores* and the next step, or ``None`` when there is none."""
    if not stores:
        return None
    if len(stores) <= _LISTED:
        named = ", ".join(str(store) for store in stores)
    else:
        named = f"{stores[0]} and {len(stores) - 1} more beside it"
    held = "It holds copies" if len(stores) == 1 else f"These {len(stores)} stores hold copies"
    return (
        f"{NOTICE}: {named}. {held} of files a recovery could not put back. APM never "
        "replays or changes a kept store, and no command clears it: restore any file you "
        "still need from it, then delete the directory yourself."
    )


_process: dict[str, bool] = {}  # a command without a Click context (a watch recheck thread)


def _named() -> dict:
    """This command's record: the root Click context's meta, else the process's."""
    import click

    ctx = click.get_current_context(silent=True)
    return ctx.find_root().meta if ctx is not None else _process


def set_aside(store: Path) -> Path:
    """A store replay sets aside this run: its own kept-note is this command's line."""
    _named()[_NAMED] = True
    return store


def name_retained() -> None:
    """Print the line once per command; a later call (a gate recheck) prints nothing."""
    from apm_cli.core.scope import get_apm_home

    named = _named()
    if named.get(_NAMED):
        return
    notice = retained_notice(retained_stores(get_apm_home() / "install-snapshots"))
    if notice is not None:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(notice, symbol="warning", err=True)
        named[_NAMED] = True
