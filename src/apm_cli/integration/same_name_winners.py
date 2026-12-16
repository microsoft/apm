"""Same-name agents, prompts and instructions: one winner per deployed path (#6610).

Two dependencies can ship a primitive that renders to the same path. Packages
integrate shallowest first, then in declaration rank (``skill_winners.declaration_order``:
direct dependencies in manifest order, transitive ones in lock order), and the
first package to claim a path in this run keeps it; a later package skips it with
one named warning. That is the #5832 depth rule and OpenAPM req-pr-003, the rule
``install/skill_winners.py`` applies to skills (#6300). The winner is a function of
the current graph only: a package this run does not integrate (a named install of
another package) still holds the paths the lockfile records for it, unless the
integrating package ranks before it, and an uninstall rebuilds the survivors in
the same rank.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

_UNRANKED = 1 << 30
Rank = tuple[int, int]
# Claimed path -> (owning dependency key, its rank, retained), per run (the run's
# materialization session); a retained claim is a lock owner this run does not integrate.
_CLAIMS: WeakKeyDictionary[Any, dict[str, tuple[str, Rank | None, bool]]] = WeakKeyDictionary()
# Dependency key -> rank, for the runs whose integration order ranked them.
_RANKS: WeakKeyDictionary[Any, dict[str, Rank]] = WeakKeyDictionary()
# Folder -> its resolved path, per run: a claim costs one realpath per folder.
_FOLDERS: WeakKeyDictionary[Any, dict[Path, Path]] = WeakKeyDictionary()
# Resolved folder -> the retained lock claims in it, merged when a claim first resolves it.
_PENDING: WeakKeyDictionary[Any, dict[Path, list[tuple[str, str, Rank]]]] = WeakKeyDictionary()


def _claim_key(scope: Any, path: Path) -> str:
    """*path* under its resolved folder, so a symlinked folder claims as its target.

    A folder resolves once per run, on its first claim; the retained lock claims seeded
    in it (keyed by the same resolved folder) join the run's claims then, so a folder
    no claim touches costs no realpath.
    """
    path = Path(os.path.normpath(path))
    folders = _FOLDERS.setdefault(scope, {})
    folder = folders.get(path.parent)
    if folder is None:
        folder = folders[path.parent] = path.parent.resolve()
        claims = _CLAIMS.setdefault(scope, {})
        pending = _PENDING.get(scope, {})
        # Retained claims wait under the folder the lock names (lexical) and, once
        # seen, its target: a linked folder (~/.claude -> dotfiles) meets both (#6693).
        waiting = [*pending.pop(path.parent, ()), *pending.pop(folder, ())]
        for name, key, rank in sorted(waiting, key=lambda entry: entry[2]):
            claims.setdefault((folder / name).as_posix(), (key, rank, True))
    return (folder / path.name).as_posix()


class _ReplayRun:
    """The claim scope of one audit replay, which has no materialization session."""


_REPLAY: ContextVar[_ReplayRun | None] = ContextVar("same_name_replay", default=None)


def integration_order(ctx: Any, deps: Sequence[Any]) -> list[Any]:
    """*deps* shallowest first, then in declaration rank; stable otherwise.

    The run's ranks are recorded for its claims, and every package of the current
    graph this run does not integrate claims the paths its lock entry records.
    """
    from apm_cli.install.skill_winners import _graph_entries, declaration_order

    graph = getattr(ctx, "dependency_graph", None)
    tree = getattr(graph, "dependency_tree", None)
    depth: dict[str, int] = {}
    for node in getattr(tree, "nodes", {}).values():
        key = node.dependency_ref.get_unique_key()
        depth[key] = min(depth.get(key, node.depth), node.depth)
    lockfile = getattr(ctx, "existing_lockfile", None)
    package = getattr(ctx, "apm_package", None)
    declared = declaration_order(
        package.get_all_apm_dependencies() if package else (), lockfile, _graph_entries(graph)
    )
    ranks = {key: (level, declared.get(key, _UNRANKED)) for key, level in depth.items()}
    skill = getattr(ctx, "integrators", {}).get("skill")
    session = getattr(skill, "_materialization_session", None)
    if session is not None:
        _RANKS[session] = ranks
        integrated = {dep_ref.get_unique_key() for dep_ref in deps}
        root = getattr(ctx, "project_root", None)
        if root is not None and _frozen(ctx):
            # A frozen install reproduces the lock: its recorded owners hold their paths.
            _seed_recorded(session, lockfile, Path(root).resolve(), ranks)
        _seed_retained(session, ranks, integrated, lockfile, root)

    def rank(item: tuple[int, Any]) -> tuple[int, int, int]:
        index, dep_ref = item
        return (*ranks.get(dep_ref.get_unique_key(), (_UNRANKED, _UNRANKED)), index)

    return [dep_ref for _, dep_ref in sorted(enumerate(deps), key=rank)]


def _frozen(ctx: Any) -> bool:
    from apm_cli.install.service import InstallService

    try:
        return bool(InstallService.frozen_disposition(ctx).replay)
    except Exception:
        return False


def locked_integration_order(lockfile: Any, package: Any) -> list[Any]:
    """The lock's packages in the order a full install integrates them (#6610).

    The lock is the current graph: shallowest first, then in declaration rank, as
    :func:`integration_order` ranks a resolved graph. A replay prints in this order
    so its output matches the full pipeline's.
    """
    from apm_cli.install.skill_winners import declaration_order

    rows = [row for row in lockfile.get_all_dependencies() if row.get_unique_key() != "."]
    declared = declaration_order(package.get_all_apm_dependencies() if package else (), lockfile)

    def rank(item: tuple[int, Any]) -> tuple[int, int, int]:
        index, row = item
        key = row.get_unique_key()
        return (
            row.depth if row.depth is not None else _UNRANKED,
            declared.get(key, _UNRANKED),
            index,
        )

    return [row for _, row in sorted(enumerate(rows), key=rank)]


def _seed_retained(session, ranks, integrated, lockfile, project_root) -> None:
    """Claim, for each graph package this run does not integrate, its locked paths."""
    if lockfile is None or project_root is None:
        return
    pending = _PENDING.setdefault(session, {})
    resolved = set(_FOLDERS.setdefault(session, {}).values())
    claims = _CLAIMS.setdefault(session, {})
    # One realpath per run: deploy refuses a link below the root, so a lock path under
    # the resolved root names its physical folder and meets a claim's resolved one.
    root = Path(project_root).resolve()
    # Rank order, never the lock's serialization order: when two retained owners ship
    # identical bytes, the higher-ranked one holds the path (#6693 review).
    rows = sorted(
        ((key, row) for key, row in lockfile.dependencies.items() if key in ranks),
        key=lambda item: ranks[item[0]],
    )
    for key, row in rows:
        if key in integrated:
            continue
        for path in row.deployed_files or ():
            written = Path(os.path.normpath(root / path))
            if written.parent in resolved:
                claims.setdefault(written.as_posix(), (key, ranks[key], True))
            else:
                pending.setdefault(written.parent, []).append((written.name, key, ranks[key]))


def rebuild_rank(lockfile: Any, declared: dict[str, int]):
    """The sort key that puts an uninstall's ``(dep_ref, ...)`` survivor rebuild plan in
    declaration rank (locked depth, then ``declaration_order``); ``sort`` keeps ties."""
    depths = {key: row.depth for key, row in (lockfile.dependencies.items() if lockfile else ())}

    def key(entry: tuple) -> tuple[int, int]:
        dep_key = entry[0].get_unique_key()
        return (depths.get(dep_key, _UNRANKED), declared.get(dep_key, _UNRANKED))

    return key


def replay_in_rank(
    prepared: Sequence[tuple],
    declared: dict[str, int],
    *,
    lockfile: Any = None,
    render_root: Path | None = None,
) -> Iterator[tuple]:
    """Audit replay's ``(lock_dep, ...)`` entries in install's integration order.

    While the replay loop runs, same-name paths are claimed as install claims
    them, so the replay renders the winner install deployed and reports no drift.
    """

    def rank(item: tuple[int, tuple]) -> tuple[int, int, int]:
        index, entry = item
        lock_dep = entry[0]
        key = lock_dep.get_unique_key()
        depth = getattr(lock_dep, "depth", None)
        return (depth if isinstance(depth, int) else _UNRANKED, declared.get(key, _UNRANKED), index)

    token = _REPLAY.set(_ReplayRun())
    try:
        if render_root is not None:
            seed_recorded_owners(lockfile, render_root)
        yield from (entry for _, entry in sorted(enumerate(prepared), key=rank))
    finally:
        _REPLAY.reset(token)


def seed_recorded_owners(lockfile: Any, render_root: Path) -> None:
    """In the audit replay in progress, each path the lock records holds its recorded
    owner, as replay keeps skills' recorded owners: replay restores what install
    deployed, and moving a winner is a writable install's job (#6751 review)."""
    scope = _REPLAY.get()
    if scope is not None:
        _seed_recorded(scope, lockfile, Path(render_root))


def _seed_recorded(scope: Any, lockfile: Any, root: Path, ranks=None) -> None:
    """Every path *lockfile* records holds its recorded owner in *scope*'s run (replay,
    and a frozen install that must reproduce the lock), the higher-ranked owner first."""
    if lockfile is None:
        return
    claims = _CLAIMS.setdefault(scope, {})
    rows = lockfile.get_all_dependencies()
    if ranks:
        rows = sorted(rows, key=lambda row: ranks.get(row.get_unique_key(), (_UNRANKED, _UNRANKED)))
    for row in rows:
        owner = row.get_unique_key()
        for path in row.deployed_files or ():
            if not path.endswith(("/", "\\")):
                rank = (ranks or {}).get(owner)
                claims.setdefault(_claim_key(scope, root / path), (owner, rank, False))


def claim_scope(session: Any) -> Any:
    """The run whose claims apply: install's session, else the audit replay in progress."""
    return session if session is not None else _REPLAY.get()


def claim(scope: Any, path: Path, owner: str) -> str:
    """Claim *path* for *owner* in *scope*'s run; return the owner that holds it.

    The first claim of the run holds a path. A retained lock owner holds it too,
    unless *owner* ranks before it (then *owner* takes it over).
    """
    claims = _CLAIMS.setdefault(scope, {})
    rank = _RANKS.get(scope, {}).get(owner)
    key = _claim_key(scope, path)
    held = claims.get(key)
    if (
        held is None
        or held[0] == owner
        or (held[2] and rank is not None and held[1] is not None and rank < held[1])
    ):
        claims[key] = (owner, rank, False)
        return owner
    return held[0]


def lost_claim_message(rel_path: str, winner: str, loser: str) -> str:
    """The one warning for a same-name primitive a later package does not deploy."""
    return (
        f"{rel_path}: {winner} and {loser} both ship this file; kept {winner}'s "
        f"(shallower, or declared first), skipped {loser}'s. Rename one of the files."
    )
