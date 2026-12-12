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
    """The deployed lock rows a root reaches: one breadth-first walk down ``resolved_by``."""
    from collections import defaultdict

    from ..deps.lockfile_lookup import locked_row_for

    rows = [row for row in lock.get_package_dependencies() if _deployed(row)]
    # A legacy ``resolved_by`` names its parent by repository path alone; that
    # path identifies a parent only when no other host locks the same path. Only
    # distinct hosts count: two packages of one repository on one host agree.
    hosts: dict[str, set[Any]] = defaultdict(set)
    for row in lock.get_package_dependencies():
        hosts[row.canonical_repo_url].add((row.host, row.port))
    paths = Counter({path: len(found) for path, found in hosts.items()})
    # A lock written under a ``replace:`` block (even an empty one) records exact
    # parent keys (``lockfile_parent_identity``); its ``replacements`` says so.
    exact_keys = lock.replacements is not None
    children: dict[str, list[LockedDependency]] = defaultdict(list)
    for row in rows:
        if row.depth > 1 and row.resolved_by:
            children[row.resolved_by].append(row)
    reached: list[LockedDependency] = []
    visited: set[int] = set()
    queue: list[Any] = []
    # A root's children count only through its own deployed lock row: a root with
    # no row, or a row without deployment evidence, proves no child (#5991).
    for root in roots:
        row = locked_row_for(lock, root)
        if row is not None and _deployed(row) and id(row) not in visited:
            visited.add(id(row))
            reached.append(row)
            queue.append(row)
    while queue:
        parent = queue.pop(0)
        for key in _identities(parent, paths, exact_keys=exact_keys):
            for child in children.pop(key, ()):
                if id(child) not in visited:
                    visited.add(id(child))
                    reached.append(child)
                    queue.append(child)
    return reached


def _identities(dep: Any, paths: Counter[str], *, exact_keys: bool) -> list[str]:
    """The keys a child's ``resolved_by`` may name *dep* by (``lockfile_parent_identity``).

    A bare repository path names a parent only when no other host locks that
    path, unless the lock records exact parent keys (replacement-enabled).
    """
    key, path = dep.get_unique_key(), dep.canonical_repo_url
    ambiguous = paths.get(path, 0) > 1 and not exact_keys
    keys = [] if ambiguous and key == path else [key]
    # Only a locked row, matched by its full identity, lends its bare path: a declared
    # reference on another host must never borrow that path's children.
    # An exact-keys lock names every parent by its unique key, so a bare path there
    # only ever names the default-host parent: no row lends it to another host.
    if not exact_keys and not ambiguous and path != key and isinstance(dep, LockedDependency):
        keys.append(path)
    return keys


def _deployed(row: LockedDependency) -> bool:
    """A row counts once it records what was deployed: a commit, a registry hash, a local
    path, or the content hash of a proxy archive or a replacement source."""
    if row.source == "registry":
        return bool(row.resolved_hash)
    if row.resolved_commit or row.local_path:
        return True
    anchored = bool(row.registry_prefix) or row.replacement is not None
    return anchored and bool(row.content_hash)
