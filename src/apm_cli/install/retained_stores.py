"""Retained deploy-journal stores: the one owner of how every reader treats them (#6470).

A restore that cannot complete keeps its pre-install copies: the store gets a
``RETAINED`` marker and is renamed ``retained-*`` (a failed rename leaves it
``deploy-*`` with the marker). APM never replays, moves or removes such a store.
Every journal reader asks :func:`is_retained` and each command names what it
found once, through :func:`retained_notice`. Standard library only: the CLI's
unfinished-install gate imports this before any command runs.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

STORE_PREFIX = "deploy-"
RETAINED_PREFIX = "retained-"
RETAINED_MARKER = "RETAINED"


def is_retained(store: Path | str) -> bool:
    """Whether *store* holds copies a failed restore retained: never a journal to replay."""
    store = Path(store)
    return store.name.startswith(RETAINED_PREFIX) or os.path.lexists(store / RETAINED_MARKER)


def is_journal_store(store: Path | str) -> bool:
    """Whether *store* is a deploy journal a reader may replay: ``deploy-*``, not retained."""
    store = Path(store)
    return (
        store.name.startswith(STORE_PREFIX)
        and not store.name.endswith(".owner")
        and not is_retained(store)
    )


def retained_stores(store_parent: Path | str) -> list[Path]:
    """Every retained store under *store_parent*, sorted; one directory scan."""
    found: list[Path] = []
    try:
        with os.scandir(store_parent) as entries:
            for entry in entries:
                if not entry.name.startswith((STORE_PREFIX, RETAINED_PREFIX)):
                    continue
                if entry.name.endswith(".owner") or not entry.is_dir(follow_symlinks=False):
                    continue
                if is_retained(entry.path):
                    found.append(Path(entry.path))
    except OSError:
        return []
    return sorted(found)


def _remove_command(store: Path, *, windows: bool) -> str:
    if windows:  # PowerShell: a literal path, single quotes doubled
        quoted = "'" + str(store).replace("'", "''") + "'"
        return f"Remove-Item -Recurse -LiteralPath {quoted}"
    return f"rm -r {shlex.quote(str(store))}"


def retained_notice(stores: list[Path], *, windows: bool = os.name == "nt") -> str:
    """The one diagnostic a command prints for *stores*: where they are and what to do."""
    places = ", ".join(str(store) for store in stores)
    removes = "; ".join(f'"{_remove_command(store, windows=windows)}"' for store in stores)
    return (
        f"Pre-install copies from an install that could not be restored are kept at "
        f"{places}. APM never replays or removes them. Review them against your "
        f"deployed files, then run {removes}."
    )
