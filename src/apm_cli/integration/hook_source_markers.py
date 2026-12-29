"""Canonical hook source marker resolution shared by install and audit replay (#7884)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def _lockfile_identities(lockfile, apm_modules: Path) -> list[tuple[str, str]]:
    """Return ``(relative_install_path, canonical_marker)`` for package dependencies."""
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    identities: list[tuple[str, str]] = []
    for locked_dependency in lockfile.get_package_dependencies():
        dependency = locked_dependency.to_dependency_ref()
        identities.append(
            (
                dependency.get_install_path(apm_modules).relative_to(apm_modules).as_posix(),
                dependency_hook_source_marker(dependency),
            )
        )
    return identities


def lockfile_leaf_identities(lockfile) -> dict[str, set[str]]:
    """Index locked package dependencies once as ``{leaf_name: {canonical_markers}}``."""
    try:
        identities = _lockfile_identities(lockfile, Path("apm_modules"))
    except (AttributeError, OSError, TypeError, ValueError, KeyError):
        return {}
    by_leaf: dict[str, set[str]] = {}
    for relative_path, canonical_identity in identities:
        by_leaf.setdefault(Path(relative_path).name, set()).add(canonical_identity)
    return by_leaf


def _leaf_identities_from_lockfile(
    lockfile,
    legacy_marker: str,
    leaf_identities: Mapping[str, set[str]] | None = None,
) -> set[str]:
    index = leaf_identities if leaf_identities is not None else lockfile_leaf_identities(lockfile)
    return set(index.get(legacy_marker, ()))


def _lock_root_holding(package_info, dependency_ref, project_root: Path) -> Path:
    """The lockfile directory whose ``apm_modules`` holds the package: *project_root*,
    or ``$APM_HOME`` at user scope, where files deploy under HOME instead."""
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.core.scope import InstallScope, get_apm_dir

    install_path = getattr(package_info, "install_path", None)
    if install_path is None:
        return project_root
    try:
        for root in (project_root, get_apm_dir(InstallScope.USER)):
            expected = dependency_ref.get_install_path(root / APM_MODULES_DIR)
            if os.path.realpath(expected) == os.path.realpath(install_path):
                return root
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return project_root


def _leaf_identities(lock_root: Path, legacy_marker: str) -> tuple[set[str], bool]:
    from apm_cli.integration.hook_ownership import lockfile_dependency_identities

    identities, lockfile_readable = lockfile_dependency_identities(lock_root)
    matching = {
        canonical_identity
        for relative_path, canonical_identity in identities
        if Path(relative_path).name == legacy_marker
    }
    return matching, lockfile_readable


def _dependency_legacy_marker_is_unambiguous(
    dependency_ref,
    project_root: Path,
    legacy_marker: str,
    *,
    package_info=None,
    lockfile=None,
    leaf_identities: Mapping[str, set[str]] | None = None,
    user_scope: bool | None = None,
) -> bool:
    from apm_cli.integration.hook_ownership import _no_lock, dependency_hook_source_marker

    if dependency_ref is None:
        return False
    canonical = dependency_hook_source_marker(dependency_ref)
    if leaf_identities is not None or lockfile is not None:
        matching = _leaf_identities_from_lockfile(lockfile, legacy_marker, leaf_identities)
        lockfile_readable = True
        is_user_scope = bool(user_scope)
    else:
        lock_root = _lock_root_holding(package_info, dependency_ref, project_root)
        matching, lockfile_readable = _leaf_identities(lock_root, legacy_marker)
        is_user_scope = lock_root != project_root
    if not lockfile_readable or matching != {canonical}:
        return False
    if not is_user_scope:
        return True
    if legacy_marker == "_local":
        return False  # the user's own root hooks there, never a dependency's (as before)
    # A project rooted at HOME shares the user-scope config files; a leaf its own
    # lock also names may be that project's record, so it stays unattributed.
    shared, shared_readable = _leaf_identities(project_root, legacy_marker)
    if shared_readable:
        return not shared
    return _no_lock(project_root)


def resolve_hook_source_markers(
    primary: str,
    package_name: str,
    project_root: Path,
    *,
    root_local: bool = False,
    dependency_ref=None,
    package_info=None,
    lockfile=None,
    leaf_identities: Mapping[str, set[str]] | None = None,
    user_scope: bool | None = None,
    dependency_sources: set[str] | None = None,
) -> tuple[str, frozenset[str]]:
    """Return ``(primary, legacy_markers)`` for one hook owner (install and audit).

    The single authority deciding which legacy leaf marker is safe to attribute
    to *primary*:
    - Root-local package: *package_name* is not claimed by any installed dependency.
    - Dependency: the owning lockfile maps *package_name* only to *primary*, and
      at user scope no project lock at *project_root* also claims it.
    """
    from apm_cli.integration.hook_ownership import dependency_hook_sources

    legacy: set[str] = set()
    if primary != package_name:
        root_legacy_is_unambiguous = False
        if root_local:
            known_dependency_sources = (
                dependency_sources
                if dependency_sources is not None
                else dependency_hook_sources(project_root)
            )
            root_legacy_is_unambiguous = package_name not in known_dependency_sources
        if root_legacy_is_unambiguous or _dependency_legacy_marker_is_unambiguous(
            dependency_ref,
            project_root,
            package_name,
            package_info=package_info,
            lockfile=lockfile,
            leaf_identities=leaf_identities,
            user_scope=user_scope,
        ):
            legacy.add(package_name)
    return primary, frozenset(legacy)
