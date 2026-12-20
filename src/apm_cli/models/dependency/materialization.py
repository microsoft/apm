"""Case-preserving dependency materialization path migration."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol

from ...core.remediation import DEPENDENCY_ALIAS_INVALID, PACKAGE_DIRECTORY_COLLISION
from ...utils.github_host import default_host
from ...utils.path_security import PathTraversalError, ensure_path_within, validate_path_segments
from .object_fields import parse_alias_override

if TYPE_CHECKING:
    from ...install.resolution_staging import ResolutionStagingSession
    from .reference import DependencyReference

_DUPLICATE_PACKAGE_DIRECTORIES = PACKAGE_DIRECTORY_COLLISION.bind(
    fix="inspect the duplicates under apm_modules/ and keep the intended package"
)


class MaterializationPathCollisionError(ValueError):
    """Raised when one canonical identity has multiple physical paths."""


class MaterializationPathReader(Protocol):
    """Filesystem read seam for platform-neutral casing tests."""

    def exists(self, path: Path) -> bool:
        """Return whether *path* exists."""

    def is_dir(self, path: Path) -> bool:
        """Return whether *path* is a directory."""

    def iterdir(self, path: Path) -> Iterable[Path]:
        """Yield children of *path*."""

    def samefile(self, left: Path, right: Path) -> bool:
        """Return whether two spellings address the same entry."""

    def invalidate(self, *paths: Path) -> None:
        """Discard cached directory listings affected by a rename."""


class _NativeMaterializationPathReader:
    def exists(self, path: Path) -> bool:
        return path.exists()

    def is_dir(self, path: Path) -> bool:
        return path.is_dir()

    def iterdir(self, path: Path) -> Iterable[Path]:
        return path.iterdir()

    def samefile(self, left: Path, right: Path) -> bool:
        return os.path.samefile(left, right)

    def invalidate(self, *paths: Path) -> None:
        return None


_NATIVE_READER = _NativeMaterializationPathReader()


@dataclass(frozen=True)
class _MaterializationCasePolicy:
    """Component-level casing rules for one materialized dependency path."""

    casefold_parts: frozenset[int]
    partial_repo_part: tuple[int, str, str] | None = None


class CachedMaterializationPathReader:
    """Thread-safe directory-listing cache for one resolution attempt."""

    def __init__(
        self,
        delegate: MaterializationPathReader = _NATIVE_READER,
    ) -> None:
        self._delegate = delegate
        self._children: dict[Path, tuple[Path, ...]] = {}
        self._lock = threading.RLock()

    def exists(self, path: Path) -> bool:
        return self._delegate.exists(path)

    def is_dir(self, path: Path) -> bool:
        return self._delegate.is_dir(path)

    def iterdir(self, path: Path) -> Iterable[Path]:
        key = path.absolute()
        with self._lock:
            if key not in self._children:
                self._children[key] = tuple(self._delegate.iterdir(path))
            return self._children[key]

    def samefile(self, left: Path, right: Path) -> bool:
        return self._delegate.samefile(left, right)

    def invalidate(self, *paths: Path) -> None:
        with self._lock:
            for path in paths:
                self._children.pop(path.absolute(), None)
        self._delegate.invalidate(*paths)


def build_materialization_path(
    dependency: DependencyReference,
    apm_modules_dir: Path,
) -> Path:
    """Build the source-cased path for one dependency below ``apm_modules``."""
    dependency = dependency.ownership_reference
    if dependency.is_marketplace:
        raise ValueError(
            "Cannot compute install path for unresolved marketplace dependency "
            f"'{dependency.marketplace_plugin_name}@{dependency.marketplace_name}'"
        )

    alias = parse_alias_override(dependency.alias)
    if alias is not None:
        result = apm_modules_dir / alias
        try:
            resolved = ensure_path_within(result, apm_modules_dir)
        except PathTraversalError as exc:
            raise PathTraversalError(
                f"Invalid dependency alias {alias!r}: unsafe destination {result}. "
                + DEPENDENCY_ALIAS_INVALID.bind(
                    fix="inspect the alias path without removing its target and choose "
                    "a separate package directory for the alias in apm.yml"
                ).sentence()
            ) from exc
        if resolved == ensure_path_within(apm_modules_dir, apm_modules_dir):
            raise PathTraversalError(
                f"Invalid dependency alias {alias!r}: destination resolves to apm_modules itself. "
                + DEPENDENCY_ALIAS_INVALID.bind(
                    fix="choose a separate package directory for the alias in apm.yml"
                ).sentence()
            )
        return result

    if dependency.is_local and dependency.local_path:
        pkg_dir_name = Path(dependency.local_path).name
        validate_path_segments(
            pkg_dir_name,
            context="local package path",
            reject_empty=True,
        )
        if dependency.declaring_parent:
            identity = dependency.anchored_local_path or dependency.local_path
            parent_slot = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
            result = apm_modules_dir / "_local" / parent_slot / pkg_dir_name
        else:
            result = apm_modules_dir / "_local" / pkg_dir_name
        ensure_path_within(result, apm_modules_dir)
        return result

    repo_parts = dependency.repo_url.split("/")
    validate_path_segments(dependency.repo_url, context="repo_url")
    if dependency.virtual_path:
        validate_path_segments(dependency.virtual_path, context="virtual_path")

    result: Path | None = None
    if dependency.is_virtual:
        if dependency.is_virtual_subdirectory():
            if dependency.is_azure_devops() and len(repo_parts) >= 3:
                result = apm_modules_dir.joinpath(
                    repo_parts[0],
                    repo_parts[1],
                    repo_parts[2],
                    dependency.virtual_path,
                )
            elif len(repo_parts) >= 2:
                result = apm_modules_dir.joinpath(
                    *repo_parts,
                    dependency.virtual_path,
                )
        else:
            package_name = dependency.get_virtual_package_name()
            if dependency.is_azure_devops() and len(repo_parts) >= 3:
                result = apm_modules_dir / repo_parts[0] / repo_parts[1] / package_name
            elif len(repo_parts) >= 2:
                result = apm_modules_dir / repo_parts[0] / package_name
    elif dependency.is_azure_devops() and len(repo_parts) >= 3:
        result = apm_modules_dir / repo_parts[0] / repo_parts[1] / repo_parts[2]
    elif len(repo_parts) >= 2:
        result = apm_modules_dir.joinpath(*repo_parts)

    if result is None:
        result = apm_modules_dir.joinpath(*repo_parts)
    ensure_path_within(result, apm_modules_dir)
    return result


def materialization_dir_name(dependency: DependencyReference) -> str:
    """The last segment of :func:`build_materialization_path`, derived without resolving.

    A name is a lexical fact (an ``alias:``, a local directory, a virtual
    package or the repository leaf), so it costs no ``realpath``; the builder
    still guards every write.
    """
    dependency = dependency.ownership_reference
    if dependency.is_marketplace:
        raise ValueError("an unresolved marketplace dependency has no install directory")
    alias = parse_alias_override(dependency.alias)
    if alias is not None:
        name = PurePosixPath(alias).name
    elif dependency.is_local and dependency.local_path:
        name = Path(dependency.local_path).name
    elif dependency.is_virtual and dependency.is_virtual_subdirectory():
        name = PurePosixPath(dependency.virtual_path).name
    elif dependency.is_virtual:
        name = dependency.get_virtual_package_name()
    else:
        name = dependency.repo_url.split("/")[-1]
    if not name or name in (".", ".."):
        raise ValueError(f"no install directory name for {dependency.repo_url!r}")
    return name


def nested_materialization_pairs(
    dependencies: Iterable[DependencyReference],
    apm_modules_dir: Path,
) -> list[tuple[DependencyReference, DependencyReference]]:
    """Return ``(outer, inner)`` pairs whose package directories nest.

    A package materialized inside another package's directory (a repository
    and its own subdirectory package) is deleted with it and hidden from the
    installed-package scan, so such declarations cannot coexist. Comparison is
    case-folded because the directories nest on case-insensitive filesystems.
    """
    located: list[tuple[PurePosixPath, DependencyReference]] = []
    for dependency in dependencies:
        try:
            path = build_materialization_path(dependency, apm_modules_dir)
        except (ValueError, PathTraversalError):
            continue
        located.append((PurePosixPath(path.as_posix().casefold()), dependency))
    # Quadratic over root declarations only (direct + dev); n stays small.
    return [
        (outer, inner)
        for outer_path, outer in located
        for inner_path, inner in located
        if outer_path in inner_path.parents
    ]


def package_dirs_inside(
    outer: DependencyReference,
    others: Iterable[DependencyReference],
    apm_modules_dir: Path,
) -> list[PurePosixPath]:
    """Directories of *others* materialized strictly inside *outer*'s, relative to it.

    A repository and its own subdirectory package (``path: ./plugins/sub``)
    nest this way. Nesting is case-folded like
    :func:`nested_materialization_pairs`; each result keeps the inner package's
    own spelling.
    """
    try:
        outer_path = PurePosixPath(build_materialization_path(outer, apm_modules_dir).as_posix())
    except (ValueError, PathTraversalError):
        return []
    folded = PurePosixPath(outer_path.as_posix().casefold())
    inside: list[PurePosixPath] = []
    for dependency in others:
        try:
            path = PurePosixPath(build_materialization_path(dependency, apm_modules_dir).as_posix())
        except (ValueError, PathTraversalError):
            continue
        if folded in PurePosixPath(path.as_posix().casefold()).parents:
            inside.append(PurePosixPath(*path.parts[len(outer_path.parts) :]))
    return inside


def nested_root_declaration_message(outer: DependencyReference, inner: DependencyReference) -> str:
    """The one refusal wording for a repository declared beside its own subdirectory (#3699)."""
    return (
        f"{outer.get_identity()} and its subdirectory package {inner.get_identity()} "
        "cannot both be declared in apm.yml: the subdirectory package would be "
        "installed inside the repository package. Keep only one of them."
    )


class MaterializationSlots:
    """Claim ``apm_modules`` directories so distinct packages never share one.

    The layout is host-blind, so ``owner/repo`` from two hosts (or two
    dependencies with the same ``alias:``) map to one directory. Resolution
    claims each package's directory before fetching it; a second, distinct
    identity on a claimed directory is a manifest error, not a race (#3696).
    Local sources are no exception: two local identities on one
    ``_local/<name>`` slot would silently drop one (#6544). One source reached
    through several declarations keeps one identity, so it still reuses its
    slot (#3401); so do two root spellings of one directory (``./a`` and
    ``./b/../a``, a link, another case or an absolute path), which resolve
    against *source_root* to one file. Comparison is case-folded like the
    nesting check.
    """

    def __init__(self, apm_modules_dir: Path, source_root: Path | None = None) -> None:
        self._modules_dir = apm_modules_dir
        self._source_root = source_root
        self._claims: dict[str, tuple[DependencyReference, DependencyReference | None]] = {}

    def claim(
        self,
        dependency: DependencyReference,
        parent: DependencyReference | None = None,
    ) -> str | None:
        """Claim *dependency*'s directory; describe a distinct package already on it.

        *parent* is the declaring package, or ``None`` for a root declaration.
        """
        try:
            path = build_materialization_path(dependency, self._modules_dir)
        except (ValueError, PathTraversalError):
            return None
        claimant = self._claims.setdefault(path.as_posix().casefold(), (dependency, parent))
        other, other_parent = claimant
        if other.get_unique_key() == dependency.get_unique_key():
            return None
        if parent is None and other_parent is None and self._same_root_source(other, dependency):
            return None
        relative = PurePosixPath(
            "apm_modules", *_relative_parts(path, self._modules_dir)
        ).as_posix()
        return (
            f"{_declaration_label(other, other_parent)} and "
            f"{_declaration_label(dependency, parent)} are different packages "
            f"that would both install to {relative}. Remove one of them, or set "
            "'alias:' on one so it installs to its own directory."
        )

    def _same_root_source(self, first: DependencyReference, second: DependencyReference) -> bool:
        """Return whether two root local declarations name one existing directory."""
        if self._source_root is None:
            return False
        try:
            return os.path.samefile(self._root_source(first), self._root_source(second))
        except (OSError, ValueError):
            return False

    def _root_source(self, dependency: DependencyReference) -> Path:
        reference = dependency.ownership_reference
        if not (reference.is_local and reference.local_path):
            raise ValueError("not a local dependency")
        raw = Path(reference.local_path).expanduser()
        return raw if raw.is_absolute() else self._source_root / raw


def _declaration_label(dependency: DependencyReference, parent: DependencyReference | None) -> str:
    """Return a host-qualified declaration label with its declaring parent.

    A local path prints in the one redacted text form (``local_path_field``).
    """
    dependency = dependency.ownership_reference
    label = _identity_label(dependency)
    if not dependency.is_local:
        host = (dependency.host or default_host()).lower()
        if not label.lower().startswith((f"{host}/", f"{host}:")):
            label = f"{host}/{label}"
    if parent is not None:
        label = f"{label} (required by {_identity_label(parent.ownership_reference)})"
    return label


def _identity_label(dependency: DependencyReference) -> str:
    identity = dependency.get_identity()
    if not dependency.is_local:
        return identity
    from apm_cli.core.json_envelope import local_path_field

    return local_path_field(identity, mode="text") or identity


def _relative_parts(desired: Path, apm_modules_dir: Path) -> tuple[str, ...]:
    """Validate and return *desired* components below ``apm_modules``."""
    ensure_path_within(desired, apm_modules_dir)
    try:
        relative = desired.absolute().relative_to(apm_modules_dir.absolute())
    except ValueError as exc:
        raise MaterializationPathCollisionError(
            f"Package directory escapes apm_modules/: {desired}"
        ) from exc
    return relative.parts


def _candidate_matches(
    desired_parts: Sequence[str],
    candidate_relatives: Iterable[PurePosixPath],
    policy: _MaterializationCasePolicy,
) -> list[PurePosixPath]:
    """Return candidates matching the dependency's component casing contract."""
    return sorted(
        (
            candidate
            for candidate in candidate_relatives
            if _parts_match(desired_parts, candidate.parts, policy)
        ),
        key=lambda value: value.as_posix(),
    )


def _parts_match(
    desired_parts: Sequence[str],
    candidate_parts: Sequence[str],
    policy: _MaterializationCasePolicy,
) -> bool:
    """Compare path parts without casefolding in-repository virtual paths."""
    if len(desired_parts) != len(candidate_parts):
        return False
    for index, (desired, candidate) in enumerate(zip(desired_parts, candidate_parts, strict=True)):
        if not _component_matches(index, desired, candidate, policy):
            return False
    return True


def _component_matches(
    index: int,
    desired: str,
    candidate: str,
    policy: _MaterializationCasePolicy,
) -> bool:
    """Compare one materialized path component under the identity contract."""
    if index in policy.casefold_parts:
        return desired.casefold() == candidate.casefold()
    partial = policy.partial_repo_part
    if partial is not None and index == partial[0]:
        repo_name, suffix = partial[1:]
        if not candidate.endswith(suffix):
            return False
        candidate_repo = candidate[: -len(suffix)] if suffix else candidate
        return candidate_repo.casefold() == repo_name.casefold()
    return desired == candidate


def _case_policy(dependency: DependencyReference) -> _MaterializationCasePolicy:
    """Return case-insensitive repository components and exact virtual components."""
    repo_parts = dependency.repo_url.split("/")
    if not dependency.is_virtual or dependency.is_virtual_subdirectory():
        return _MaterializationCasePolicy(
            casefold_parts=frozenset(range(len(repo_parts))),
        )

    package_name = dependency.get_virtual_package_name()
    repo_name = repo_parts[-1]
    suffix = package_name[len(repo_name) :]
    return _MaterializationCasePolicy(
        casefold_parts=frozenset({0}),
        partial_repo_part=(1, repo_name, suffix),
    )


def find_case_equivalent_materialization_path(
    desired: Path,
    apm_modules_dir: Path,
    *,
    dependency: DependencyReference,
    reader: MaterializationPathReader = _NATIVE_READER,
    candidate_relatives: Iterable[PurePosixPath] | None = None,
    match_complete_path: bool = False,
) -> Path | None:
    """Find a case-equivalent path; optionally allow ambiguous parent prefixes.

    With ``match_complete_path`` only complete package paths count, so
    distinct repositories under case-variant owners are not collisions
    (install relocation and read-only consumers use this). The default
    prefix walk fails on any case-variant prefix.
    """
    desired_parts = _relative_parts(desired, apm_modules_dir)
    policy = _case_policy(dependency)
    if match_complete_path and candidate_relatives is None:
        candidates = [apm_modules_dir]
        for index, desired_part in enumerate(desired_parts):
            candidates = [
                child
                for parent in candidates
                if reader.is_dir(parent)
                for child in reader.iterdir(parent)
                if _component_matches(index, desired_part, child.name, policy)
            ]
        candidate_relatives = (
            PurePosixPath(*_relative_parts(candidate, apm_modules_dir)) for candidate in candidates
        )
    if candidate_relatives is not None:
        matches = _candidate_matches(desired_parts, candidate_relatives, policy)
        if len(matches) > 1:
            rendered = ", ".join(match.as_posix() for match in matches)
            raise MaterializationPathCollisionError(
                "Found multiple package directories for one dependency: "
                f"{rendered}. {_DUPLICATE_PACKAGE_DIRECTORIES.sentence()}"
            )
        return apm_modules_dir.joinpath(*matches[0].parts) if matches else None

    current = apm_modules_dir
    for index, desired_part in enumerate(desired_parts):
        if not reader.is_dir(current):
            return None
        matches = sorted(
            (
                child
                for child in reader.iterdir(current)
                if _component_matches(index, desired_part, child.name, policy)
            ),
            key=lambda child: child.name,
        )
        if len(matches) > 1:
            rendered = ", ".join(str(match) for match in matches)
            raise MaterializationPathCollisionError(
                "Found multiple package directories for one dependency: "
                f"{rendered}. {_DUPLICATE_PACKAGE_DIRECTORIES.sentence()}"
            )
        if not matches:
            return None
        current = matches[0]
    return current


def installed_package_path(
    dependency: DependencyReference,
    apm_modules_dir: Path,
    *,
    reader: MaterializationPathReader = _NATIVE_READER,
) -> Path:
    """Return where *dependency* is materialized for read-only consumers.

    An existing case-equivalent directory (e.g. ``Microsoft/APM`` for a
    ``microsoft/apm`` declaration on a case-sensitive file system) is
    recognized without renaming it; otherwise the canonical install path.
    """
    desired = dependency.get_install_path(apm_modules_dir)
    if dependency.alias is None and dependency.has_case_insensitive_repo_identity:
        existing = find_case_equivalent_materialization_path(
            desired,
            apm_modules_dir,
            dependency=dependency,
            reader=reader,
            match_complete_path=True,
        )
        if existing is not None:
            return existing
    return desired


def _relocate_case_components(
    existing: Path,
    desired: Path,
    apm_modules_dir: Path,
    staging_session: ResolutionStagingSession,
    reader: MaterializationPathReader,
) -> None:
    """Rename case-different components top-down through the transaction.

    On a case-sensitive file system a case-variant parent may already exist
    as a distinct directory holding other packages (``test/e`` beside a stale
    ``Test/C``). The package then moves into that parent; only a distinct
    directory at the package path itself is a collision.
    """
    existing_parts = _relative_parts(existing, apm_modules_dir)
    desired_parts = _relative_parts(desired, apm_modules_dir)
    source_parent = apm_modules_dir
    target_parent = apm_modules_dir
    leaf = len(desired_parts) - 1
    for index, (existing_part, desired_part) in enumerate(
        zip(existing_parts, desired_parts, strict=True)
    ):
        source = source_parent / existing_part
        target = target_parent / desired_part
        if source.parts != target.parts:
            if reader.exists(target) and not reader.samefile(source, target):
                if index == leaf:
                    raise MaterializationPathCollisionError(
                        "Package directory casing collides between "
                        f"{source} and {target}. "
                        + PACKAGE_DIRECTORY_COLLISION.bind(
                            fix="inspect both directories and keep the intended package"
                        ).sentence()
                    )
                source_parent, target_parent = source, target
                continue
            staging_session.relocate_path(source, target)
            reader.invalidate(source_parent, target_parent)
        source_parent = target_parent = target


def prepare_materialization_path(
    dependency: DependencyReference,
    apm_modules_dir: Path,
    staging_session: ResolutionStagingSession,
    *,
    reader: MaterializationPathReader = _NATIVE_READER,
    on_migrate: Callable[[Path, Path], None] | None = None,
) -> Path:
    """Return the display-cased path, transactionally migrating stale casing."""
    dependency = dependency.ownership_reference
    desired = dependency.get_install_path(apm_modules_dir)
    if dependency.alias is not None or not dependency.has_case_insensitive_repo_identity:
        return desired

    # Distinct packages under case-variant owner directories are not a
    # collision; only two physical paths for this package are.
    existing = find_case_equivalent_materialization_path(
        desired,
        apm_modules_dir,
        dependency=dependency,
        reader=reader,
        match_complete_path=True,
    )
    if existing is None or existing.parts == desired.parts:
        return desired
    _relocate_case_components(
        existing,
        desired,
        apm_modules_dir,
        staging_session,
        reader,
    )
    if on_migrate is not None:
        on_migrate(existing, desired)
    return desired
