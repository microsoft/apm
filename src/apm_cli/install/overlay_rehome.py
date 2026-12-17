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
    orphans: object = None,
    writing: bool = True,
) -> tuple[dict[str, dict], dict[str, list], list[dict]]:
    """``(rows, roots, orphans)`` with a project this one displaced moved to the folder it left.

    When this project moved (its recorded offset is not its current one) into a
    folder another identity's root still names, and that identity's folder now
    sits at the folder this project left (two projects swapped folders), that
    project's rows and root move there, so this save neither overwrites its row
    nor drops its root or exclude line.

    A verified swap re-homes the other project even when this save is empty (its last
    output retired), so that project's files never drop out of the exclude block.
    A displaced project found anywhere else is never dropped: when this save is
    *writing* rows (so it takes that root), its rows and root become *orphans*, kept with their exclude lines (over-excluding is the safe
    side) and named once; its own next save reclaims them by root identity. An empty
    save claims no root, so it leaves an unverified displacement as it is.

    cost: one stat, only on the first save after a move into a recorded folder.
    """
    from apm_cli.install.overlay_state import _worktree_root

    kept = [o for o in orphans or () if isinstance(o, dict) and o.get("root") != identity]
    here = project_root.resolve().as_posix()
    displaced = [ident for root, ident in roots.items() if root == here and ident != identity]
    if not displaced and (
        swap := _swap_after_move(project_root, previous, roots, identity, offset)
    ):
        displaced, recorded = [swap[0]], swap[1]  # the checkout moved, then they swapped
    if not displaced:
        return dict(previous), dict(roots), kept
    moved = None
    if recorded is not None and recorded != offset:
        worktree = _worktree_root(project_root)
        vacated = (worktree if recorded == "." else worktree / recorded).resolve()
        try:
            status = os.stat(vacated)
            pair = [status.st_dev, status.st_ino]
            moved = next((i for i in displaced if list(i)[:2] == pair), None)
        except OSError:
            moved = None
    if moved is None:
        if not writing:  # an empty save claims no root (it keeps theirs)
            return dict(previous), dict(roots), kept
        return _orphaned(previous, roots, displaced, kept, here)
    old = "" if offset == "." else offset + "/"
    new = "" if recorded == "." else recorded + "/"
    rows = {key: row for key, row in previous.items() if row.get("root") != moved}
    for key, row in previous.items():
        if row.get("root") == moved:
            name = key[len(old) :] if key.startswith(old) else key
            rows[new + name] = {**row, "project": recorded}
    rehomed = {root: ident for root, ident in roots.items() if ident != moved}
    rehomed[vacated.as_posix()] = moved
    return rows, rehomed, kept


def rehomed_paths(project_root: Path) -> set[str]:
    """Worktree paths of every receipt row once this project's save re-homes a verified
    swap: a pre-write cover excludes them before that save publishes (#6858 review).
    An unverified displacement is left as it is (no orphaning and no note here).

    cost: one state read and one identity stat per run's cover; the re-home's own stat
    only when this project moved into a recorded folder."""
    from apm_cli.install.overlay_state import (
        _offset,
        _read_state,
        _receipt_files,
        _recorded_offset,
        _root_identity,
    )

    data = _read_state(project_root).get("receipt")
    roots = dict(data.get("roots", {})) if isinstance(data, dict) else {}
    identity = _root_identity(project_root)
    recorded = _recorded_offset(project_root, roots, identity)
    rows, _, _ = rehome_displaced(
        project_root,
        _receipt_files(project_root),
        roots,
        identity,
        recorded,
        _offset(project_root),
        writing=False,
    )
    return set(rows)


def _swap_after_move(
    project_root: Path,
    previous: Mapping[str, dict],
    roots: Mapping[str, list],
    identity: list,
    offset: str,
) -> tuple[list, str] | None:
    """``(the other identity, this project's old offset)`` when the whole checkout moved
    and this project then swapped folders with another (#6853 review, FXrBz), else None.

    The roots still name the old checkout (under the new one too, after a move up into
    its parent folder, #6863 review), so neither absolute path matches. Each project's
    old checkout is its root minus the offset its rows recorded (never any other
    ancestor, #6863 review): another identity with the same old checkout, recorded at
    this project's current offset, is the candidate, and only the folder at this
    project's old offset in the current checkout holding that identity proves the swap
    (one stat).
    """
    import json

    from apm_cli.install.overlay_state import _worktree_root

    # Identities nest lists (the git dirs' (dev, ino) pairs): keyed by their JSON text.
    recorded: dict[str, str] = {}
    for row in previous.values():
        if isinstance(row, dict) and isinstance(row.get("root"), list):
            recorded.setdefault(json.dumps(row["root"]), row.get("project", "."))

    def checkout(root: str, ident: list) -> Path | None:
        project = recorded.get(json.dumps(ident))
        parts = () if project in (None, ".") else Path(project).parts
        if project is None or Path(root).parts[len(Path(root).parts) - len(parts) :] != parts:
            return None
        return Path(*Path(root).parts[: len(Path(root).parts) - len(parts)])

    old = recorded.get(json.dumps(identity))
    if old in (None, offset):
        return None
    worktree = _worktree_root(project_root)
    for root, ident in roots.items():
        if ident != identity or (base := checkout(root, ident)) is None:
            continue
        here = [
            other
            for path, other in roots.items()
            if other != identity
            and recorded.get(json.dumps(other)) == offset
            and checkout(path, other) == base
        ]
        if not here:
            continue
        status = _unlinked_folder(worktree, old)
        if status is None:
            continue
        for other in here:
            if list(other)[:2] == [status.st_dev, status.st_ino]:
                return other, old
    return None


def _unlinked_folder(worktree: Path, relative: str) -> os.stat_result | None:
    """``lstat`` of *worktree*/*relative* when no component below *worktree* is a link,
    else None: a folder reached through a link (the leaf or any parent; a symlink or a
    Windows junction) is never swap proof (#6863 review). cost: one lstat per path
    component."""
    from apm_cli.utils.path_security import is_link_stat

    path, status = worktree, None
    try:
        status = os.lstat(path)
        for part in () if relative == "." else Path(relative).parts:
            path = path / part
            status = os.lstat(path)
            if is_link_stat(status):
                return None
    except OSError:
        return None
    return status


def _orphaned(previous, roots, displaced, kept, here) -> tuple[dict, dict, list[dict]]:
    """Move *displaced* identities' rows and roots out of the keyed maps into orphans."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.console import _rich_info

    lost = list(displaced)
    rows = {key: row for key, row in previous.items() if row.get("root") not in lost}
    new = [{"path": key, **row} for key, row in previous.items() if row.get("root") in lost]
    if new:
        names = ", ".join(sorted(o["path"] for o in new))
        note = kept_note(
            f"personal files another project recorded at {names}",
            "that project moved and was not found where this one came from",
            "Their recorded paths stay excluded from git, but where that project moved is "
            "not known: run install again in the moved project before staging its files.",
        )
        _rich_info(note, symbol="info")
    remaining = {root: ident for root, ident in roots.items() if ident not in lost}
    return rows, remaining, [*kept, *new]


def receipt_payload(
    project_root: Path,
    files: Mapping,
    previous: Mapping[str, dict],
    roots: Mapping[str, list],
    identity: list,
    recorded: str | None,
    offset: str,
    prefix: str,
    orphans: list[dict] = (),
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
    # A root stays while a row carries its identity: a sibling of a moved checkout
    # keeps it though its old path is no longer under the worktree (#6683 FWN0-).
    owners = [entry.get("root") for entry in merged.values()]
    payload = {
        # A project whose receipt is empty leaves the map; the others keep theirs.
        "roots": {
            root: identity
            for root, identity in sorted(roots.items())
            if root == project_root.resolve().as_posix()
            or _root_offset(project_root, root) in live
            or identity in owners
        },
        "files": dict(sorted(merged.items())),
        **({"orphans": sorted(orphans, key=lambda o: o["path"])} if orphans else {}),
    }
    # Orphans keep their exclude lines: the rows the exclude block is written from.
    return {**{o["path"]: o for o in orphans}, **merged}, payload


def owned_rows(data: Mapping, identity: list, recorded: str | None) -> dict[str, dict]:
    """This identity's receipt rows by worktree path: its own files, or, when it has no
    root yet (it is back after its folder moved), its orphans (QL on #6841, FVv27)."""
    from apm_cli.install.overlay_state import _owned_by

    if recorded is not None:
        return {p: e for p, e in data["files"].items() if _owned_by(e, identity, recorded)}
    return {
        o["path"]: o
        for o in data.get("orphans") or ()
        if isinstance(o, dict) and o.get("root") == identity and isinstance(o.get("path"), str)
    }


def keep_orphaned(project_root: Path, unwanted: set[str]) -> set[str]:
    """The *unwanted* names a retire keeps because they are this project's orphans: their
    files stay (still excluded, now re-recorded here) and are named once (FVv27)."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.install.overlay_state import _read_state, _recorded_offset, _root_identity
    from apm_cli.utils.console import _rich_info

    data = _read_state(project_root).get("receipt")
    if not unwanted or not isinstance(data, dict) or not data.get("orphans"):
        return set()
    identity = _root_identity(project_root)
    if _recorded_offset(project_root, data.get("roots", {}), identity) is not None:
        return set()
    kept = sorted(unwanted)
    _rich_info(
        kept_note(
            ", ".join(kept),
            "they were recorded before this project moved, so they are not removed",
            "Delete them yourself if you no longer need them.",
        ),
        symbol="info",
    )
    return set(kept)


def orphan_paths(
    project_root: Path, identity: list, offset: str, state: dict | None = None
) -> list[str]:
    """Every orphan's worktree path as recorded, plus this identity's own orphans at its
    current folder (it is back after a move): the exclude block keeps them all, so no
    kept file becomes committable before a receipt is published (#6841 :280)."""
    from apm_cli.install.overlay_state import _entry_name, _read_state

    data = (_read_state(project_root) if state is None else state).get("receipt")
    paths: list[str] = []
    for orphan in (data.get("orphans") or ()) if isinstance(data, dict) else ():
        if not isinstance(orphan, dict) or not isinstance(orphan.get("path"), str):
            continue
        paths.append(orphan["path"])  # over-excluding is the safe side
        if orphan.get("root") == identity:
            name = _entry_name(orphan["path"], orphan)
            paths.append(name if offset == "." else f"{offset}/{name}")
    return paths
