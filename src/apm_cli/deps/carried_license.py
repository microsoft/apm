"""Carry a package's source licence file with what APM materializes (#3556).

A dependency that is a subdirectory of a repository is materialized from that
subdirectory only, so the repository's ``LICENSE`` (or ``COPYING`` /
``NOTICE``) at an ancestor directory never travels with it. Whole-repo
packages keep their root licence, but skills deployed from below the root
lose it. This module is the single owner of that carry:

* which file names count as a licence file;
* which file is "nearest" (package path up to the repository root);
* copying it verbatim -- bytes are never read, parsed, or interpreted;
* the lockfile record (``path``, ``source``, ``hash``) for each copy;
* the set of carried paths that the package content hash must exclude so
  existing lockfiles keep verifying (the copies are integrity-checked by
  their own recorded hash instead).

APM keeps the declared-license model of #1777: nothing here detects or
infers a licence from file text.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from apm_cli.utils import content_hash as _content_hash
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    has_symlink_component,
    validate_path_segments,
)

__all__ = [
    "CarriedLicense",
    "RepositoryLicense",
    "carried_copies_intact",
    "carried_license_paths",
    "carry_licenses",
    "is_license_file_name",
    "read_repository_license",
    "records_from_lock_data",
    "records_to_lock_data",
    "verify_locked_package",
]

_EXACT_NAMES = {"LICENSE": 0, "COPYING": 2, "NOTICE": 3}
_LICENSE_PREFIX = "LICENSE."
# Never descend into VCS metadata or nested dependency trees when looking for
# skill directories inside a materialized package.
_SKIPPED_DIRS = frozenset({".git", "apm_modules", "node_modules"})
_SKILL_MANIFEST = "SKILL.md"
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class CarriedLicense:
    """One verbatim licence copy that APM placed inside a materialized package.

    ``path`` is the copy's location relative to the package root, ``source``
    is the original file relative to the repository root at the locked
    commit, and ``hash`` is :func:`compute_file_hash` of its bytes.
    """

    path: str
    source: str
    hash: str


def _license_rank(name: str) -> int | None:
    upper = name.upper()
    if upper in _EXACT_NAMES:
        return _EXACT_NAMES[upper]
    if upper.startswith(_LICENSE_PREFIX) and len(upper) > len(_LICENSE_PREFIX):
        return 1
    return None


def is_license_file_name(name: str) -> bool:
    """Return whether *name* is ``LICENSE``, ``LICENSE.*``, ``COPYING`` or ``NOTICE``."""
    return _license_rank(name) is not None


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _licence_in(directory: Path) -> Path | None:
    """Return the highest-precedence regular licence file directly in *directory*."""
    try:
        names = os.listdir(directory)
    except OSError:
        return None
    ranked = sorted(
        (rank, name)
        for name in names
        if (rank := _license_rank(name)) is not None and _is_regular_file(directory / name)
    )
    return directory / ranked[0][1] if ranked else None


def _has_licence(directory: Path) -> bool:
    return _licence_in(directory) is not None


def _nearest_licence(start: Path, stop: Path) -> Path | None:
    """Walk from *start* up to and including *stop*; return the nearest licence."""
    current = start
    while True:
        found = _licence_in(current)
        if found is not None:
            return found
        if current in (stop, current.parent):
            return None
        current = current.parent


def _copy_verbatim(data: bytes, destination: Path) -> bool:
    """Write *data* unless anything (file, directory or link) already sits there."""
    if os.path.lexists(destination):
        return False
    destination.write_bytes(data)
    return True


def _skill_dirs(package_root: Path) -> list[Path]:
    found: list[Path] = []
    for directory, directories, files in os.walk(package_root, followlinks=False):
        directories[:] = sorted(
            name
            for name in directories
            if name not in _SKIPPED_DIRS and not (Path(directory) / name).is_symlink()
        )
        current = Path(directory)
        if current != package_root and _SKILL_MANIFEST in files:
            found.append(current)
    return found


@dataclass(frozen=True)
class RepositoryLicense:
    """The nearest repository licence above a subdirectory package, read in memory."""

    source: str
    data: bytes


def read_repository_license(
    repository_root: Path, package_subpath: str
) -> RepositoryLicense | None:
    """Read the nearest licence from *package_subpath* up to the repository root.

    Returns ``None`` when the package directory already holds a regular
    licence file (it travels as package content) or none is in range. Read
    before the checkout is discarded so the copy can be written after the
    package is validated and normalized.
    """
    validate_path_segments(package_subpath, context="package path", reject_empty=True)
    repository_root = Path(repository_root).resolve()
    prefix = PurePosixPath(package_subpath.replace("\\", "/").strip("/"))
    package_dir = repository_root.joinpath(*prefix.parts)
    ensure_path_within(package_dir, repository_root)
    if package_dir == repository_root or _has_licence(package_dir):
        return None
    found = _nearest_licence(package_dir.parent, repository_root)
    if found is None:
        return None
    ensure_path_within(found, repository_root)
    return RepositoryLicense(
        source=found.relative_to(repository_root).as_posix(), data=found.read_bytes()
    )


def checked_license(
    repository_root: Path, package_subpath: str, commit: str | None
) -> RepositoryLicense | None:
    """:func:`read_repository_license`, refused unless its bytes are the verified commit's."""
    from ..cache.checkout_verify import require_verified_bytes

    found = read_repository_license(repository_root, package_subpath)
    if found is not None:
        require_verified_bytes(repository_root, commit, found.source, found.data, package_subpath)
    return found


def carry_licenses(
    package_root: Path,
    *,
    repository_root: Path | None = None,
    package_subpath: str = "",
    repository_license: RepositoryLicense | None = None,
) -> tuple[CarriedLicense, ...]:
    """Copy the nearest licence into *package_root* and next to each skill in it.

    Subdirectory packages pass the *repository_license* read with
    :func:`read_repository_license` (or a still-present *repository_root*);
    whole-repo packages pass neither, as their root licence is already
    package content. Call this after validation so normalization never
    duplicates an unrecorded copy. Directories that already hold a licence
    file keep it untouched. Returns the copies made, sorted by path; an empty
    tuple means the package is materialized exactly as before.
    """
    package_root = Path(package_root)
    prefix = PurePosixPath(package_subpath.replace("\\", "/").strip("/"))
    if package_subpath:
        validate_path_segments(package_subpath, context="package path", reject_empty=True)
    if repository_license is None and repository_root is not None and package_subpath:
        repository_license = read_repository_license(repository_root, package_subpath)
    carried: dict[str, CarriedLicense] = {}

    if repository_license is not None and not _has_licence(package_root):
        name = PurePosixPath(repository_license.source).name
        if is_license_file_name(name) and _copy_verbatim(
            repository_license.data, package_root / name
        ):
            carried[name] = CarriedLicense(
                path=name,
                source=repository_license.source,
                hash=compute_file_hash(package_root / name),
            )

    for skill_dir in _skill_dirs(package_root):
        if _has_licence(skill_dir):
            continue
        found = _nearest_licence(skill_dir.parent, package_root)
        if found is None:
            continue
        ensure_path_within(found, package_root)
        destination = skill_dir / found.name
        if not _copy_verbatim(found.read_bytes(), destination):
            continue
        found_rel = found.relative_to(package_root).as_posix()
        origin = carried.get(found_rel)
        rel = destination.relative_to(package_root).as_posix()
        carried[rel] = CarriedLicense(
            path=rel,
            source=origin.source if origin else (prefix / found_rel).as_posix(),
            hash=compute_file_hash(destination),
        )
    return tuple(carried[key] for key in sorted(carried))


def carried_license_paths(records: Iterable[CarriedLicense]) -> frozenset[str]:
    """Return the package-relative paths the package content hash excludes."""
    return frozenset(record.path for record in records)


def carried_copies_intact(package_root: Path, records: Iterable[CarriedLicense]) -> bool:
    """Return whether every recorded copy is a contained regular file with its hash."""
    package_root = Path(package_root)
    for record in records:
        copy = package_root.joinpath(*PurePosixPath(record.path).parts)
        if (
            has_symlink_component(package_root, copy)
            or not _is_regular_file(copy)
            or compute_file_hash(copy) != record.hash
        ):
            return False
    return True


def verify_locked_package(
    package_root: Path,
    expected_hash: str,
    records: Iterable[CarriedLicense],
    *,
    framed: bool,
    whole_tree: bool = False,
    nested: Iterable[str] = (),
    descendants: Iterable[str] | None = None,
) -> bool:
    """Verify a cached package against its locked hash and carried licence copies.

    *framed* is the lock row's ``content_hash_framed``: the stream its
    lockfile version records. *whole_tree* also fails a tree the hash does not
    fully cover (links, special files), in the same walk. *nested* names the
    directories of nested rows (``nested_packages.locked_nested_dirs``), also
    excluded: each is verified against its own row. *descendants* (default
    *nested*) are the folders of every nested row, whose markers a lock written
    before 1.0.1 never hashed.
    """
    records = tuple(records)
    if not carried_copies_intact(package_root, records):
        return False
    carried, nested = carried_license_paths(records), frozenset(nested)
    if _content_hash.verify_package_hash(
        package_root,
        expected_hash,
        exclude=carried | nested,
        framed=framed,
        whole_tree=whole_tree,
    ):
        return True
    from apm_cli.install.nested_packages import matches_pre_nested_hash

    below = nested if descendants is None else frozenset(descendants)
    return matches_pre_nested_hash(
        package_root, expected_hash, carried, below, framed=framed, whole_tree=whole_tree
    )


def verified_framed_digest(
    package_root: Path, legacy_hash: str, records: Iterable[CarriedLicense]
) -> str | None:
    """Framed digest of a cached package whose legacy-stream hash still verifies.

    Lockfile promotion to version 4 re-hashes a carried row only from bytes
    that match its recorded version 1-3 hash and intact licence copies.
    """
    records = tuple(records or ())
    try:
        if not carried_copies_intact(package_root, records):
            return None
        digests = _content_hash.compute_package_digests(
            package_root, exclude=carried_license_paths(records)
        )
    except (OSError, ValueError):
        return None
    return digests.framed if digests.legacy == legacy_hash else None


def records_to_lock_data(records: Iterable[CarriedLicense]) -> list[dict[str, str]]:
    """Serialize carried licences for ``apm.lock.yaml``."""
    return [{"path": r.path, "source": r.source, "hash": r.hash} for r in records]


def _valid_relpath(value: Any, *, licence_name: bool) -> bool:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        return False
    try:
        validate_path_segments(value, context="carried licence", reject_empty=True)
    except PathTraversalError:
        return False
    return not licence_name or is_license_file_name(PurePosixPath(value).name)


def records_from_lock_data(data: Any) -> tuple[CarriedLicense, ...]:
    """Parse lockfile entries, dropping anything that is not a safe licence copy."""
    if not isinstance(data, list):
        return ()
    records: dict[str, CarriedLicense] = {}
    for item in data:
        if not isinstance(item, Mapping):
            continue
        path, source, digest = item.get("path"), item.get("source"), item.get("hash")
        if (
            _valid_relpath(path, licence_name=True)
            and _valid_relpath(source, licence_name=True)
            and isinstance(digest, str)
            and _SHA256.fullmatch(digest) is not None
        ):
            records.setdefault(path, CarriedLicense(path=path, source=source, hash=digest))
    return tuple(records[key] for key in sorted(records))
