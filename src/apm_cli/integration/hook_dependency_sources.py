"""Installed dependency roots a merged hook entry may name as its source.

Moved out of ``apm_cli/integration/hook_ownership.py`` unchanged to keep it within the
module budget; it re-exports these names.
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.core.scope import manifest_file
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    has_symlink_component,
    validate_path_segments,
)


def safe_dependency_path(apm_modules: Path, relative_path: str) -> Path | None:
    """Return a lockfile dependency path without escaping apm_modules."""
    try:
        validate_path_segments(
            relative_path,
            context="lockfile dependency path",
            reject_empty=True,
        )
        package_path = apm_modules / Path(relative_path)
        ensure_path_within(package_path, apm_modules)
        if has_symlink_component(apm_modules, package_path):
            return None
        return package_path
    except (OSError, PathTraversalError, RuntimeError, TypeError):
        return None


def is_dependency_package_dir(path: Path) -> bool:
    """Return True when a path looks like an installed package root."""
    try:
        hooks = path / "hooks"
        apm_hooks = path / ".apm" / "hooks"
        apm_yml = manifest_file(path)
        skill_md = path / "SKILL.md"
        return (
            (hooks.is_dir() and not hooks.is_symlink())
            or (apm_hooks.is_dir() and not apm_hooks.is_symlink())
            or (apm_yml.is_file() and not apm_yml.is_symlink())
            or (skill_md.is_file() and not skill_md.is_symlink())
        )
    except OSError:
        return False


def add_dependency_source(
    sources: set[str],
    package_path: Path,
    apm_modules: Path,
) -> bool:
    """Add legacy leaf and canonical install-path markers for one package."""
    try:
        if (
            not package_path.is_dir()
            or package_path.is_symlink()
            or not is_dependency_package_dir(package_path)
        ):
            return False
        sources.add(package_path.name)
        sources.add(package_path.relative_to(apm_modules).as_posix())
        return True
    except (OSError, ValueError):
        return False


def child_dependency_dirs(path: Path) -> list[Path]:
    """Return direct non-hidden child dirs without following symlink roots."""
    try:
        if path.is_symlink() or not path.is_dir():
            return []
        return sorted(
            [
                child
                for child in path.iterdir()
                if not child.is_symlink() and child.is_dir() and not child.name.startswith(".")
            ],
            key=lambda child: child.name,
        )
    except OSError:
        return []


def collect_known_subdirectory_sources(
    sources: set[str],
    repo_root: Path,
    apm_modules: Path,
) -> None:
    """Collect sources from known virtual subdirectory layouts."""
    for namespace in ("collections", "skills"):
        for package_path in child_dependency_dirs(repo_root / namespace):
            add_dependency_source(sources, package_path, apm_modules)

    apm_dir = repo_root / ".apm"
    try:
        if apm_dir.is_symlink() or not apm_dir.is_dir():
            return
    except OSError:
        return
    for primitive in ("agents", "commands", "hooks", "instructions", "prompts", "skills"):
        for package_path in child_dependency_dirs(apm_dir / primitive):
            add_dependency_source(sources, package_path, apm_modules)


def collect_remote_dependency_sources(
    sources: set[str],
    namespace: Path,
    apm_modules: Path,
) -> None:
    """Collect fallback sources from explicit remote install layouts."""
    if add_dependency_source(sources, namespace, apm_modules):
        return

    for repo_or_project in child_dependency_dirs(namespace):
        if add_dependency_source(sources, repo_or_project, apm_modules):
            continue
        collect_known_subdirectory_sources(sources, repo_or_project, apm_modules)
        for ado_repo in child_dependency_dirs(repo_or_project):
            if add_dependency_source(sources, ado_repo, apm_modules):
                continue
            collect_known_subdirectory_sources(sources, ado_repo, apm_modules)


def collect_local_dependency_sources(
    sources: set[str],
    local_namespace: Path,
    apm_modules: Path,
) -> None:
    """Collect direct and parent-anchored local package roots."""
    for local_package in child_dependency_dirs(local_namespace):
        if add_dependency_source(sources, local_package, apm_modules):
            continue
        for anchored_package in child_dependency_dirs(local_package):
            add_dependency_source(sources, anchored_package, apm_modules)


def bounded_dependency_hook_sources(apm_modules: Path) -> set[str]:
    """Fallback source scan limited to known apm_modules package layouts."""
    sources: set[str] = set()
    for package_root in child_dependency_dirs(apm_modules):
        if package_root.name == "_local":
            collect_local_dependency_sources(sources, package_root, apm_modules)
            continue
        collect_remote_dependency_sources(sources, package_root, apm_modules)
    return sources
