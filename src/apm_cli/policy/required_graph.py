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
    """The deployed lock rows a root reaches, walking ``resolved_by`` from the roots down."""
    from ..deps.lockfile_lookup import locked_row_for

    rows = [row for row in lock.get_package_dependencies() if _deployed(row)]
    parents: set[str] = set()
    reached: list[LockedDependency] = []
    for root in roots:
        parents.update(_identities(root))
        row = locked_row_for(lock, root)
        if row is not None and _deployed(row) and row not in reached:
            reached.append(row)
            parents.update(_identities(row))
    pending = [row for row in rows if row not in reached and row.depth > 1]
    while True:
        found = [row for row in pending if row.resolved_by in parents]
        if not found:
            return reached
        for row in found:
            pending.remove(row)
            reached.append(row)
            parents.update(_identities(row))


def _identities(dep: Any) -> set[str]:
    """The keys a child's ``resolved_by`` may name this dependency by (``lockfile_parent_identity``)."""
    return {dep.get_unique_key(), dep.canonical_repo_url}


def _deployed(row: LockedDependency) -> bool:
    """A remote row is deployed once it records the commit it was fetched at."""
    return bool(row.resolved_commit) or bool(row.local_path) or row.source == "registry"
