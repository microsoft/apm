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
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..deps.lockfile import LockedDependency

if TYPE_CHECKING:
    from ..deps.lockfile import LockFile


class LockEvidence:
    """The installed packages a lock row is verified against (#6018, P2).

    Whether a row is installed is decided per row, by its install directory
    under ``apm_modules``; there is no third state. An installed row must be
    corroborated: a parent's installed manifest declares each child it reaches,
    and a row anchored by ``content_hash`` alone (a proxy archive or a
    replacement source) hashes to that value. On a fresh checkout (the row is
    not installed) the committed lock is the evidence: its structural rules
    apply, and a transitive row counts only through files it alone records as
    deployed, all present inside the project. Anything unreadable, missing or
    contradictory proves nothing (fail closed).
    """

    def __init__(self, modules_dir: Path) -> None:
        from ..deps.lock_parent_placement import installed_manifest_children

        self._modules_dir = modules_dir
        self._project = modules_dir.parent
        # The one installed-manifest reader, shared with legacy parent placement.
        self.declared_children = (
            installed_manifest_children(modules_dir) if modules_dir.is_dir() else None
        )
        self._claims: Counter[str] | None = None
        self._owners: dict[str, str] = {}
        self._lock: LockFile | None = None

    def bind(self, lock: LockFile) -> None:
        """Index which rows claim each deployed path, and the ledger's recorded owners."""
        from ..core.deployment_ledger import DeploymentLedgerCodec

        self._lock = lock
        rows = lock.get_package_dependencies()
        self._claims = Counter(path for row in rows for path in set(row.deployed_files or ()))
        try:
            self._owners = DeploymentLedgerCodec.active_file_owners(lock)
        except (ValueError, KeyError):
            self._owners = {}

    def installed(self, row: LockedDependency) -> bool:
        if self.declared_children is None:
            return False
        try:
            return row.to_dependency_ref().get_install_path(self._modules_dir).is_dir()
        except (OSError, ValueError):
            return False

    def declares(self, parent: LockedDependency, child: LockedDependency) -> bool:
        """Whether *parent* is installed and its installed manifest declares *child*."""
        if self.declared_children is None or not self.installed(parent):
            return False
        declared = self.declared_children(parent)
        return declared is not None and child.get_unique_key() in declared

    def proves_edge(self, parent: LockedDependency, child: LockedDependency) -> bool:
        """Decided per edge: an installed parent's manifest must declare the child; under
        a parent that is not installed, the child must pass the deployed-file rule
        whatever its own install directory holds."""
        if self.installed(parent):
            return self.declares(parent, child)
        return self.files_proven(child)

    def files_proven(self, row: LockedDependency) -> bool:
        """A fresh checkout's proof that a transitive row was deployed: files only it
        records (and the ledger, where it names an owner, credits to it), all present
        inside the project under the deploy containment rule."""
        from ..utils.path_security import PathTraversalError, ensure_path_within

        files = list(row.deployed_files or ())
        if not files or self._claims is None:
            return False
        key = row.get_unique_key()
        for rel in files:
            if self._claims[rel] != 1 or self._owners.get(rel, key) != key:
                return False
            relative = Path(rel)
            if relative.is_absolute() or ".." in relative.parts:
                return False
            try:
                target = ensure_path_within(self._project / relative, self._project)
            except (PathTraversalError, OSError, ValueError):
                return False
            if not target.exists():
                return False
        return True

    def content_matches(self, row: LockedDependency) -> bool:
        if not self.installed(row):
            return True
        from ..install.nested_packages import locked_hash_exclusions
        from ..utils.content_hash import compute_package_hash, same_package_digest

        try:
            path = row.to_dependency_ref().get_install_path(self._modules_dir)
            exclude = locked_hash_exclusions(row, self._lock)
            observed = compute_package_hash(
                path, exclude=exclude, framed=getattr(row, "content_hash_framed", True)
            )
        except (OSError, ValueError):
            return False
        return same_package_digest(observed, row.content_hash or "")


def required_presence_graph(
    declared: Iterable[Any],
    *,
    resolved: Iterable[Any] = (),
    lock: LockFile | None = None,
    evidence: LockEvidence | None = None,
) -> list[Any]:
    """Every dependency ``require`` may find, declared roots first.

    *declared* are the project's own roots (after ``replace:``), kept first and
    in declaration order so an entry that identifies two dependencies resolves
    to the declared one (req-pl-018). *resolved* is this install's whole
    resolution, breadth-first. *lock* adds the locked rows a declared dependency
    reaches through its ``resolved_by`` chain, only when *resolved* is empty;
    every lock-based caller passes *evidence*, the installed packages each
    edge and content-anchored row is verified against.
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
        for row in _reachable_rows(list(graph), lock, evidence):
            add(row.to_dependency_ref())
    return graph


def _reachable_rows(
    roots: Sequence[Any], lock: LockFile, evidence: LockEvidence | None = None
) -> list[LockedDependency]:
    """The deployed lock rows a root reaches: one breadth-first walk from parent to child.

    A root reaches children only through its own matched, deployed lock row.
    """
    from ..deps.lockfile_lookup import locked_row_for

    every = lock.get_package_dependencies()
    if evidence is not None:
        evidence.bind(lock)
    children = _children_by_parent(every, lock, evidence)
    reached: list[LockedDependency] = []
    visited: set[int] = set()
    queue: list[LockedDependency] = []
    for root in roots:
        row = locked_row_for(lock, root)
        if row is None or not _deployed(row, evidence) or id(row) in visited:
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
        if evidence is not None and not _lends(parent, evidence):
            continue
        for child in children.pop(id(parent), ()):
            if (
                _deployed(child, evidence)
                and id(child) not in visited
                and (evidence is None or evidence.proves_edge(parent, child))
            ):
                visited.add(id(child))
                reached.append(child)
                queue.append(child)
    return reached


def _children_by_parent(
    rows: Sequence[LockedDependency], lock: LockFile, evidence: LockEvidence | None = None
) -> dict[Any, list]:
    """Map each parent row (by ``id``) to its children; unmatched exact keys stay by key.

    A lock written under a ``replace:`` block (even an empty one) records exact
    parent keys (``lockfile_parent_identity``). A legacy lock records a parent's
    repository path, so its edges are placed one level up by
    ``place_legacy_lock_parents``, which consults the installed manifests when
    several rows share that path at that depth. Without installed manifests such
    an edge (another host, or another package of the same repository) proves no
    parent and is dropped (fail closed).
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

    reader = evidence.declared_children if evidence is not None else None
    placed = place_legacy_lock_parents(rows, reader).parents
    shared = Counter((row.depth, row.canonical_repo_url) for row in rows)
    for row in rows:
        parent = placed.get(row.get_unique_key())
        if parent is None:
            continue
        # A shared path at the parent's depth is ambiguous unless the installed parent's
        # own manifest declares this child (evidence, not the mere presence of a reader).
        if shared[(parent.depth, parent.canonical_repo_url)] == 1 or (
            evidence is not None and evidence.declares(parent, row)
        ):
            children[id(parent)].append(row)
    return children


def _lends(row: LockedDependency, evidence: LockEvidence) -> bool:
    """Whether *row* may prove its children. A row anchored by ``content_hash`` alone
    (a proxy archive or a replacement source) is verifiable only against its
    installed tree; on a fresh checkout it proves no child (fail closed)."""
    if row.resolved_commit or row.local_path or row.source == "registry":
        return True
    return evidence.installed(row)


def _deployed(row: LockedDependency, evidence: LockEvidence | None = None) -> bool:
    """A row counts once it records what was deployed: a commit, a registry hash, a local
    path, or the content hash of a proxy archive or a replacement source, which
    *evidence* then verifies against the installed tree."""
    if row.source == "registry":
        return bool(row.resolved_hash)
    if row.resolved_commit or row.local_path:
        return True
    anchored = bool(row.registry_prefix) or row.replacement is not None
    if not (anchored and row.content_hash):
        return False
    return evidence is None or evidence.content_matches(row)
