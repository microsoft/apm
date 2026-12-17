"""Re-home a displaced project's personal receipt after a folder swap (#5955, #6608).

The overlay receipt (``install/overlay_state.py``) keys its rows and roots by
worktree path and proves ownership by folder identity. Split from that owner
(its 1000-line cap), which calls :func:`rehome_displaced` from ``save_receipt``
and stays the receipt's only writer.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def rehome_displaced(
    project_root: Path,
    previous: Mapping[str, dict],
    roots: Mapping[str, list],
    identity: list,
    recorded: str | None,
    offset: str,
) -> tuple[dict[str, dict], dict[str, list]]:
    """``(rows, roots)`` with a project this one displaced moved to the folder it left.

    When this project moved (its recorded offset is not its current one) into a
    folder another identity's root still names, and that identity's folder now
    sits at the folder this project left (two projects swapped folders), that
    project's rows and root move there, so this save neither overwrites its row
    nor drops its root or exclude line. Anything else is returned unchanged.

    cost: one stat, only on the first save after a move into a recorded folder.
    """
    from apm_cli.install.overlay_state import _worktree_root

    here = project_root.resolve().as_posix()
    displaced = [ident for root, ident in roots.items() if root == here and ident != identity]
    if recorded is None or recorded == offset or not displaced:
        return dict(previous), dict(roots)
    worktree = _worktree_root(project_root)
    vacated = (worktree if recorded == "." else worktree / recorded).resolve()
    try:
        status = os.stat(vacated)
    except OSError:
        return dict(previous), dict(roots)
    moved = next((i for i in displaced if list(i)[:2] == [status.st_dev, status.st_ino]), None)
    if moved is None:
        return dict(previous), dict(roots)
    old = "" if offset == "." else offset + "/"
    new = "" if recorded == "." else recorded + "/"
    rows = {key: row for key, row in previous.items() if row.get("root") != moved}
    for key, row in previous.items():
        if row.get("root") == moved:
            name = key[len(old) :] if key.startswith(old) else key
            rows[new + name] = {**row, "project": recorded}
    rehomed = {root: ident for root, ident in roots.items() if ident != moved}
    rehomed[vacated.as_posix()] = moved
    return rows, rehomed


def receipt_payload(
    project_root: Path,
    files: Mapping,
    previous: Mapping[str, dict],
    roots: Mapping[str, list],
    identity: list,
    recorded: str | None,
    offset: str,
    prefix: str,
) -> tuple[dict[str, dict], dict]:
    """``(rows, payload)`` that ``save_receipt`` writes: this project's *files* replace
    only its own rows; every other project's rows and roots stay (moved verbatim from
    ``overlay_state.save_receipt``, its 1000-line cap)."""
    from apm_cli.install.overlay_state import (
        _owned_by,
        _receipt_row,
        _root_offset,
        _settled_token,
    )

    merged = {
        path: entry
        for path, entry in previous.items()
        if not _owned_by(entry, identity, offset if recorded is None else recorded)
    }
    unchanged = merged.copy()
    for name, entry in files.items():
        unchanged[prefix + name] = _receipt_row(
            _settled_token(entry, previous.get(prefix + name), refresh=False), offset, identity
        )
    refresh = unchanged != previous  # the receipt is written anyway: settle racy tokens
    for name, entry in files.items():
        entry = _settled_token(entry, previous.get(prefix + name), refresh=refresh)
        merged[prefix + name] = _receipt_row(entry, offset, identity)
    roots = {root: ident for root, ident in roots.items() if ident != identity}
    if files:
        # An empty receipt claims no root: another identity's root at this folder (a
        # reused inode) keeps its receipt, never overwritten by an empty save.
        roots[project_root.resolve().as_posix()] = identity
    live = {entry.get("project", ".") for entry in merged.values()}
    payload = {
        # A project whose receipt is empty leaves the map; the others keep theirs.
        "roots": {
            root: identity
            for root, identity in sorted(roots.items())
            if root == project_root.resolve().as_posix() or _root_offset(project_root, root) in live
        },
        "files": dict(sorted(merged.items())),
    }
    return merged, payload
