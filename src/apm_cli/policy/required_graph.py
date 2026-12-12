"""What ``dependencies.require`` is judged against: the project's resolved graph (#5991).

A required package is present when it is anywhere in the graph the project's
declared roots reach, direct or transitive. Every judge of ``require`` (the
install package gate, the MCP gates, ``apm audit --ci`` and ``apm uninstall``)
builds its subject set here, so they reach one verdict.

Presence means reachable from a declared root, never "a lock row exists": an
orphan row, or a row whose parent chain no longer reaches a root, does not
count. A locked remote row without a resolved commit was never deployed and
does not count either.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from ..deps.lockfile import LockedDependency

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile


def required_presence_graph(
    declared: Iterable[Any],
    *,
    resolved: Iterable[Any] = (),
    lock: LockFile | None = None,
) -> list[Any]:
    """Every dependency ``require`` may find, declared roots first.

    *declared* are the project's own roots (after ``replace:``), kept first and
    in declaration order so an entry that identifies two dependencies resolves
    to the declared one (req-pl-018). *resolved* is this install's whole
    resolution, breadth-first. *lock* adds the locked rows a declared dependency
    reaches through its ``resolved_by`` chain, only when *resolved* is empty.
    """
    graph: list[Any] = []
    seen: set[str] = set()

    def add(dep: Any) -> None:
        key = dep.get_unique_key()
        if key not in seen:
            seen.add(key)
            graph.append(dep)

    for dep in declared:
        add(dep)
    resolution = list(resolved)
    for dep in resolution:
        add(dep)
    # An install that resolved judges only its resolution: its lock rows may be for
    # packages it re-resolves or drops. The lock is the graph only when nothing was
    # resolved (frozen, audit and lock replay).
    if lock is not None and not resolution:
        for row in _reachable_rows(list(graph), lock):
            add(row.to_dependency_ref())
    return graph


def _reachable_rows(roots: Sequence[Any], lock: LockFile) -> list[LockedDependency]:
    """The deployed lock rows a root reaches: one breadth-first walk from parent to child.

    A root reaches children only through its own matched, deployed lock row.
    """
    from ..deps.lockfile_lookup import locked_row_for

    every = lock.get_package_dependencies()
    children = _children_by_parent(every, lock)
    reached: list[LockedDependency] = []
    visited: set[int] = set()
    queue: list[LockedDependency] = []
    for root in roots:
        row = locked_row_for(lock, root)
        if row is None or not _deployed(row) or id(row) in visited:
            continue
        visited.add(id(row))
        reached.append(row)
        queue.append(row)
        if lock.replacements is not None:
            # An exact-keys parent is named by its reference's key, which differs from
            # its row key for an explicit proxy; lend it only when no other row has it.
            ref_key = root.get_unique_key()
            owner = lock.get_dependency(ref_key)
            if ref_key != row.get_unique_key() and owner in (None, row):
                children[id(row)] = [*children.get(id(row), []), *children.pop(ref_key, [])]
    while queue:
        parent = queue.pop(0)
        for child in children.pop(id(parent), ()):
            if _deployed(child) and id(child) not in visited:
                visited.add(id(child))
                reached.append(child)
                queue.append(child)
    return reached


def _children_by_parent(rows: Sequence[LockedDependency], lock: LockFile) -> dict[Any, list]:
    """Map each parent row (by ``id``) to its children; unmatched exact keys stay by key.

    A lock written under a ``replace:`` block (even an empty one) records exact
    parent keys (``lockfile_parent_identity``). A legacy lock records a parent's
    repository path, so its edges are placed one level up by
    ``place_legacy_lock_parents``; an edge whose path names more than one row at
    that depth (another host, or another package of the same repository) proves
    no parent and is dropped (fail closed).
    """
    from collections import defaultdict

    children: dict[Any, list] = defaultdict(list)
    if lock.replacements is not None:
        by_key = {row.get_unique_key(): row for row in rows}
        for row in rows:
            if row.depth > 1 and row.resolved_by:
                parent = by_key.get(row.resolved_by)
                children[id(parent) if parent is not None else row.resolved_by].append(row)
        return children
    from ..deps.lock_parent_placement import place_legacy_lock_parents

    placed = place_legacy_lock_parents(rows).parents
    shared = Counter((row.depth, row.canonical_repo_url) for row in rows)
    for row in rows:
        parent = placed.get(row.get_unique_key())
        if parent is not None and shared[(parent.depth, parent.canonical_repo_url)] == 1:
            children[id(parent)].append(row)
    return children


def _deployed(row: LockedDependency) -> bool:
    """A row counts once it records what was deployed: a commit, a registry hash, a local
    path, or the content hash of a proxy archive or a replacement source."""
    if row.source == "registry":
        return bool(row.resolved_hash)
    if row.resolved_commit or row.local_path:
        return True
    anchored = bool(row.registry_prefix) or row.replacement is not None
    return anchored and bool(row.content_hash)
