"""Packages materialized inside another package's directory (#7330).

A repository's own subfolder package (``- path: ./plugins/sub``) lands inside
the repository's directory, and APM writes into that subfolder (the package's
normalized files, its ``.apm-pin`` marker). The subfolder is the nested row's
to hash: its own ``content_hash`` covers exactly that subtree, so the outer
package's hash leaves the whole directory out. Which directories qualify comes
only from the dependency rows (the lockfile, or this run's resolved graph that
becomes it), never from what is on disk, so an unrecorded subfolder stays
hashed by its package. Cost: path arithmetic over in-memory rows, no file
reads.
"""

from __future__ import annotations

import weakref
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency, LockFile


class NestingIndex:
    """Which packages of one lockfile (or resolved graph) sit inside another's folder.

    Built once from the rows' exact path segments below ``apm_modules``
    (:func:`~apm_cli.models.dependency.materialization.materialization_parts`):
    no filesystem call, and comparison is component-exact, so ``Plugins`` never
    claims ``plugins/sub``. Each lookup is a dictionary read.
    """

    def __init__(self, rows: Iterable[tuple[str, tuple[str, ...] | None, bool]]) -> None:
        """*rows* are ``(key, segments below apm_modules or None, records a hash)``."""
        located: dict[tuple[str, ...], str] = {}
        inner: list[tuple[str, tuple[str, ...]]] = []
        for key, parts, hashed in rows:
            if parts is None:
                continue
            located.setdefault(parts, key)
            if hashed:
                inner.append((key, parts))
        self._dirs: dict[str, set[str]] = {}
        self._below: dict[str, set[str]] = {}  # every nested row, at any depth
        self._below_keys: dict[str, dict[str, str]] = {}  # nested row key -> its folder
        self._outer: dict[str, str] = {}
        for key, parts in inner:
            for depth in range(len(parts) - 1, 0, -1):
                outer = located.get(parts[:depth])
                if outer is not None and outer != key:
                    folder = "/".join(parts[depth:]) + "/"
                    self._below.setdefault(outer, set()).add(folder)
                    self._below_keys.setdefault(outer, {}).setdefault(key, folder)
                    if key not in self._outer:
                        self._dirs.setdefault(outer, set()).add(folder)
                        self._outer[key] = outer

    def nested_dirs(self, key: str) -> frozenset[str]:
        """The ``content_hash`` exclusions for *key*: each nested package's folder,
        package-relative and ending in ``/`` (the form ``content_hash`` reads as a
        directory)."""
        return frozenset(self._dirs.get(key, ()))

    def descendant_dirs(self, key: str) -> frozenset[str]:
        """The folder of every row nested in *key*'s package, at any depth: the
        ``.apm-pin`` markers a lock written before 1.0.1 never hashed."""
        return frozenset(self._below.get(key, ()))

    def descendant_rows(self, key: str) -> dict[str, str]:
        """Each row nested in *key*'s package, at any depth: its key and its
        package-relative folder (the bytes *key*'s own hash leaves to that row)."""
        return dict(self._below_keys.get(key, {}))

    def outer_of(self, key: str) -> str | None:
        """The package whose folder holds *key*'s, if any."""
        return self._outer.get(key)


_LOCK_INDEXES: dict[int, tuple[weakref.ref, int, NestingIndex]] = {}


def lock_index(lockfile: LockFile | None) -> NestingIndex | None:
    """The :class:`NestingIndex` of *lockfile*'s rows, built once per lockfile.

    Only rows recording their own ``content_hash`` count as nested, so every byte
    left out of an outer hash is verified against a row.
    """
    if lockfile is None:
        return None
    rows = lockfile.dependencies
    cached = _LOCK_INDEXES.get(id(lockfile))
    if cached is not None and cached[0]() is lockfile and cached[1] == len(rows):
        return cached[2]
    from apm_cli.models.dependency.materialization import materialization_parts

    built = []
    for dep in rows.values():
        try:
            parts = materialization_parts(dep.to_dependency_ref())
        except (ValueError, TypeError, AttributeError):
            continue  # a row no layout can place nests nothing
        built.append((dep.get_unique_key(), parts, bool(dep.content_hash)))
    index = NestingIndex(built)
    _LOCK_INDEXES[id(lockfile)] = (weakref.ref(lockfile), len(rows), index)
    return index


def graph_index(deps: list[Any], retained: Iterable[Any] = ()) -> NestingIndex:
    """The :class:`NestingIndex` of this run's resolved graph (what the lock records),
    plus the *retained* lock rows a partial install keeps beside it."""
    from apm_cli.models.dependency.materialization import materialization_parts

    rows = [(dep.get_unique_key(), materialization_parts(dep), True) for dep in deps]
    for row in retained:
        try:
            parts = materialization_parts(row.to_dependency_ref())
        except (ValueError, TypeError, AttributeError):
            continue
        rows.append((row.get_unique_key(), parts, bool(row.content_hash)))
    return NestingIndex(rows)


def _retained_rows(ctx: Any, deps: Any) -> list[Any]:
    """The existing lock rows a partial install (``apm install <pkg>``) keeps, which the
    final lock records beside this run's graph: every row it does not resolve again,
    except the selected packages' dropped descendants (``_maybe_merge_partial``)."""
    existing = getattr(ctx, "existing_lockfile", None)
    if not getattr(ctx, "only_packages", None) or existing is None:
        return []
    resolved = {dep.get_unique_key() for dep in deps}
    dropped = set(getattr(ctx, "partial_dropped_dep_keys", ()) or ())
    dropped -= set(getattr(ctx, "partial_pinned_dep_keys", ()) or ())
    return [
        row
        for key, row in existing.dependencies.items()
        if key not in resolved and key not in dropped
    ]


def locked_nested_dirs(
    lockfile: LockFile | None, locked_dep: LockedDependency | None
) -> frozenset[str]:
    """Directories of the rows *lockfile* nests in *locked_dep*'s package."""
    index = lock_index(lockfile)
    if index is None or locked_dep is None:
        return frozenset()
    return index.nested_dirs(locked_dep.get_unique_key())


def locked_descendant_dirs(
    lockfile: LockFile | None, locked_dep: LockedDependency | None
) -> frozenset[str]:
    """Folders of every row *lockfile* nests in *locked_dep*'s package, at any depth."""
    index = lock_index(lockfile)
    if index is None or locked_dep is None:
        return frozenset()
    return index.descendant_dirs(locked_dep.get_unique_key())


def nested_copy_dir(
    lockfile: LockFile | None, locked_dep: LockedDependency | None, modules_dir: Path | None
) -> Path | None:
    """*locked_dep*'s package folder when *lockfile* nests a package in it, else ``None``."""
    if modules_dir is None or not locked_nested_dirs(lockfile, locked_dep):
        return None
    try:
        return locked_dep.to_dependency_ref().get_install_path(modules_dir)
    except (OSError, ValueError):
        return None


def run_index(ctx: Any) -> NestingIndex:
    """The :class:`NestingIndex` of this run's resolved graph, built once per graph."""
    deps = getattr(ctx, "deps_to_install", None) or ()
    cached = getattr(ctx, "_nesting_index", None)
    if cached is None or cached[0] != len(deps):
        cached = (len(deps), graph_index(list(deps), _retained_rows(ctx, deps)))
        ctx._nesting_index = cached
    return cached[1]


def resolved_nested_dirs(ctx: Any, dep_key: str) -> frozenset[str]:
    """Directories this run's resolved graph nests in *dep_key*'s package.

    The graph is what the lockfile records once the install completes, so the
    hash recorded here is the one :func:`locked_nested_dirs` later verifies.
    """
    return run_index(ctx).nested_dirs(dep_key)


def download_waves(ctx: Any, keys: list[str]) -> list[list[int]]:
    """Positions of *keys* in fetch order: a package after the one that holds it.

    Fetching a package replaces its whole folder, so a nested package fetched in
    the same batch as its outer package waits for it; otherwise the outer fetch
    could finish last and erase the nested one's bytes. Packages in one wave
    never contain each other and may be fetched in parallel.
    """
    index = run_index(ctx)
    batch = set(keys)
    depth: dict[str, int] = {}

    def depth_of(key: str) -> int:
        if key not in depth:
            outer = index.outer_of(key)
            while outer is not None and outer not in batch:
                outer = index.outer_of(outer)  # past an ancestor not fetched this time
            depth[key] = depth_of(outer) + 1 if outer is not None else 0
        return depth[key]

    waves: list[list[int]] = []
    for position, key in enumerate(keys):
        level = depth_of(key)
        waves.extend([] for _ in range(level + 1 - len(waves)))
        waves[level].append(position)
    return waves


def locked_hash_exclusions(
    locked_dep: Any, lockfile: LockFile | None, *, carried_source: object = None
) -> frozenset[str]:
    """Everything a locked row's content hash leaves out.

    The verbatim licence copies APM carried in (from *carried_source*, else the
    row) and the directories of nested rows (:func:`locked_nested_dirs`).
    """
    from apm_cli.deps.carried_license import carried_license_paths

    source = carried_source if carried_source is not None else locked_dep
    carried = carried_license_paths(getattr(source, "carried_licenses", None) or ())
    return carried | locked_nested_dirs(lockfile, locked_dep)


def matches_pre_nested_hash(
    package_path: Path,
    expected_hash: str,
    exclude: Iterable[str],
    nested: Iterable[str],
    *,
    framed: bool,
    whole_tree: bool = False,
) -> bool:
    """Whether a lock written before #7330 records these bytes.

    That lock hashed the outer package over its nested folders, minus only the
    ``.apm-pin`` markers of every nested row (*nested*, at any depth). The rule
    covers more bytes than the current one, so a match proves the copy;
    *whole_tree* also fails a tree the hash does not fully cover, as the
    current-rule check does. Cost: one more tree hash, only for a row with
    nested rows whose current-rule hash did not match.
    """
    nested = tuple(nested)
    if not nested:
        return False
    from apm_cli.install.cache_pin import MARKER_FILENAME
    from apm_cli.utils.content_hash import verify_package_hash

    files = frozenset(entry for entry in exclude if not entry.endswith("/"))
    markers = frozenset(f"{folder}{MARKER_FILENAME}" for folder in nested)
    try:
        return verify_package_hash(
            package_path,
            expected_hash,
            exclude=files | markers,
            framed=framed,
            whole_tree=whole_tree,
        )
    except (OSError, ValueError):
        return False


def nested_rows_match_lock(
    package_path: Path, locked_dep: LockedDependency | None, lockfile: LockFile | None
) -> bool:
    """Whether every row *lockfile* nests in *locked_dep*'s package, at any depth,
    still holds its locked bytes (and carried licence copies) at its folder under
    *package_path*.

    The outer row's hash leaves those folders to their own rows, so a verdict on
    the whole installed package (``apm approve``) needs both. Cost: none for a
    package with no nested rows; one tree hash per nested row otherwise.
    """
    index = lock_index(lockfile)
    if index is None or locked_dep is None:
        return True
    for key, folder in index.descendant_rows(locked_dep.get_unique_key()).items():
        nested = lockfile.dependencies.get(key)
        if nested is None or getattr(nested, "is_local_source", False):
            continue
        if not verify_locked_row(package_path / folder.rstrip("/"), nested, lockfile):
            return False
    return True


def matches_locked_hash(
    package_path: Path,
    locked_dep: Any,
    lockfile: LockFile | None,
    *,
    exclude: Iterable[str] | None = None,
    digest: str | None = None,
) -> bool:
    """Whether *package_path*'s bytes are the ones *locked_dep*'s ``content_hash`` records.

    The one hash verdict for an installed copy of a lock row (#7330, #7349): the
    row's stream, the directories of rows *lockfile* nests in it left out, and a
    lock written before 1.0.1 (which hashed those directories minus their
    markers) still verifies. *exclude* replaces the row's carried licence paths;
    *digest* is a hash of the copy the caller already took under the current rule.
    Cost: one tree hash; a second only for a row with nested rows that missed.
    """
    from apm_cli.utils.content_hash import same_package_digest, verify_package_hash

    expected = getattr(locked_dep, "content_hash", None)
    if not expected:
        return False
    nested = locked_nested_dirs(lockfile, locked_dep)
    if exclude is None:
        exclude = locked_hash_exclusions(locked_dep, lockfile)
    else:
        exclude = frozenset(exclude) | nested
    framed = getattr(locked_dep, "content_hash_framed", True)
    if digest is not None and same_package_digest(digest, expected):
        return True
    if digest is None and verify_package_hash(
        package_path, expected, exclude=exclude, framed=framed
    ):
        return True
    below = locked_descendant_dirs(lockfile, locked_dep)
    return matches_pre_nested_hash(package_path, expected, exclude, below, framed=framed)


def verify_locked_row(
    package_path: Path,
    locked_dep: Any,
    lockfile: LockFile | None,
    records: Iterable[Any] | None = None,
) -> bool:
    """Whether *package_path* holds the bytes *locked_dep* records (#7330).

    The one verifier of an installed copy against its lock row: carried licence
    copies intact, then the row's ``content_hash`` with the directories of rows
    *lockfile* nests in it left out, or (for a lock written before 1.0.1) with
    only their markers left out. *records* are this run's carried licence
    records, else the row's. Never raises: an unreadable copy does not verify.
    """
    from apm_cli.deps.carried_license import verify_locked_package

    expected = getattr(locked_dep, "content_hash", None)
    if not expected:
        return False
    if records is None:
        records = getattr(locked_dep, "carried_licenses", None) or ()
    try:
        return verify_locked_package(
            package_path,
            expected,
            records,
            framed=getattr(locked_dep, "content_hash_framed", True),
            nested=locked_nested_dirs(lockfile, locked_dep),
            descendants=locked_descendant_dirs(lockfile, locked_dep),
        )
    except (OSError, ValueError):
        return False
