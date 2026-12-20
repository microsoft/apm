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

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency.reference import DependencyReference

# build_materialization_path only needs a base to nest under; any one compares alike.
_MODULES = Path("apm_modules")


def nested_dirs(
    outer: DependencyReference, others: Iterable[DependencyReference]
) -> frozenset[str]:
    """The ``content_hash`` exclusions for packages in *others* nested inside *outer*.

    Each is a package-relative directory ending in ``/``, the form
    :func:`apm_cli.utils.content_hash.compute_package_digests` reads as a
    directory.
    """
    from apm_cli.models.dependency.materialization import package_dirs_inside

    outer_key = outer.get_unique_key()
    candidates = [
        other for other in others if not other.is_local and other.get_unique_key() != outer_key
    ]
    if not candidates:
        return frozenset()
    return frozenset(
        f"{relative.as_posix()}/" for relative in package_dirs_inside(outer, candidates, _MODULES)
    )


def locked_nested_dirs(
    lockfile: LockFile | None, locked_dep: LockedDependency | None
) -> frozenset[str]:
    """Directories of the rows *lockfile* nests in *locked_dep*'s package.

    Only rows that record their own ``content_hash`` qualify, so every byte
    left out of the outer hash is verified against a row.
    """
    if lockfile is None or locked_dep is None:
        return frozenset()
    try:
        inner = [
            dep.to_dependency_ref()
            for dep in lockfile.dependencies.values()
            if dep.content_hash and not dep.is_local_source
        ]
        return nested_dirs(locked_dep.to_dependency_ref(), inner)
    except Exception:
        return frozenset()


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


def resolved_nested_dirs(ctx: Any, dep_key: str) -> frozenset[str]:
    """Directories this run's resolved graph nests in *dep_key*'s package.

    The graph is what the lockfile records once the install completes, so the
    hash recorded here is the one :func:`locked_nested_dirs` later verifies.
    """
    deps = list(getattr(ctx, "deps_to_install", None) or ())
    outer = next((dep for dep in deps if dep.get_unique_key() == dep_key), None)
    if outer is None:
        return frozenset()
    try:
        return nested_dirs(outer, deps)
    except Exception:
        return frozenset()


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
) -> bool:
    """Whether a lock written before #7330 records these bytes.

    That lock hashed the outer package over its nested folders, minus only
    their ``.apm-pin`` markers. The rule covers more bytes than the current
    one, so a match proves the copy. Cost: one more tree hash, only for a row
    with nested rows whose current-rule hash did not match.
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
            package_path, expected_hash, exclude=files | markers, framed=framed
        )
    except (OSError, ValueError):
        return False
