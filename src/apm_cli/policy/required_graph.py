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

if TYPE_CHECKING:
    from ..deps.lockfile import LockedDependency, LockFile


def required_presence_graph(
    declared: Iterable[Any],
    *,
    resolved: Iterable[Any] = (),
    lock: LockFile | None = None,
) -> list[Any]:
    """Every dependency ``require`` may find, declared roots first.

    *declared* are the project's own roots (after ``replace:``), kept first and
    in declaration order so an entry that identifies two dependencies resolves
    to the declared one (req-pl-018). *resolved* is what this install resolved.
    *lock* adds the locked rows a declared or resolved dependency reaches
    through its ``resolved_by`` chain.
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
    for dep in resolved:
        add(dep)
    if lock is not None:
        for row in _reachable_rows(list(graph), lock):
            add(row.to_dependency_ref())
    return graph


def _reachable_rows(roots: Sequence[Any], lock: LockFile) -> list[LockedDependency]:
    """The deployed lock rows a root reaches: one breadth-first walk down ``resolved_by``."""
    from collections import defaultdict

    from ..deps.lockfile_lookup import locked_row_for

    rows = [row for row in lock.get_package_dependencies() if _deployed(row)]
    # A legacy ``resolved_by`` names its parent by repository path alone; that
    # path identifies a parent only when no other host locks the same path.
    paths = Counter(row.canonical_repo_url for row in rows)
    children: dict[str, list[LockedDependency]] = defaultdict(list)
    for row in rows:
        if row.depth > 1 and row.resolved_by:
            children[row.resolved_by].append(row)
    reached: list[LockedDependency] = []
    visited: set[int] = set()
    queue: list[Any] = []
    for root in roots:
        queue.append(root)
        row = locked_row_for(lock, root)
        if row is not None and _deployed(row) and id(row) not in visited:
            visited.add(id(row))
            reached.append(row)
            queue.append(row)
    while queue:
        parent = queue.pop(0)
        for key in _identities(parent, paths):
            for child in children.pop(key, ()):
                if id(child) not in visited:
                    visited.add(id(child))
                    reached.append(child)
                    queue.append(child)
    return reached


def _identities(dep: Any, paths: Counter[str]) -> list[str]:
    """The keys a child's ``resolved_by`` may name this dependency by (``lockfile_parent_identity``)."""
    keys = [dep.get_unique_key()]
    if paths.get(dep.canonical_repo_url, 0) <= 1:
        keys.append(dep.canonical_repo_url)
    return keys


def _deployed(row: LockedDependency) -> bool:
    """A row counts once it records what was deployed: a commit, a registry hash, or a local path."""
    if row.source == "registry":
        return bool(row.resolved_hash)
    return bool(row.resolved_commit) or bool(row.local_path)
