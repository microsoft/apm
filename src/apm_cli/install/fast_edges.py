"""Dependency edges the diff-apply fast path admits (install/diff_apply.py).

Every declared edge must be satisfied by the lock exactly as the frozen
resolver proves it; a marketplace declaration replays its lock row only when
the resolver's own replay owner (``drift.locked_marketplace_replay``) does,
under the project's ``marketplaces:`` map. Anything else declines.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any


def refuse_unproven_edges(project_root: Path, lock: Any, staged: list[tuple[Path, Path]]) -> None:
    """Every declared dependency edge must be satisfied by the lock, as the frozen resolver proves.

    Walks the root manifest (prod and dev) and each locked package's manifest
    (its verified copy: present, or staged this run) and admits each edge
    through the resolver's owner, ``ImmutableRequirements`` in frozen mode,
    without a remote resolver: a ref the lock cannot prove declines.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.deps.dependency_graph import DependencyNode
    from apm_cli.deps.immutable_requirements import (
        ImmutableRequirementError,
        ImmutableRequirements,
    )
    from apm_cli.install.diff_apply import Decline, _install_path
    from apm_cli.models.apm_package import APMPackage

    root = APMPackage.from_apm_yml(manifest_file(project_root))
    if root.replace_rules:
        raise Decline("replacement rules")
    marketplace = replayed_marketplace_edge(project_root, lock, root)
    requirements = ImmutableRequirements(root.name, None, lock, frozen=True)
    copies = {install_path: copy for copy, install_path in staged}
    queue = [
        (dep, None) for dep in (*root.get_apm_dependencies(), *root.get_dev_apm_dependencies())
    ]
    visited: set[str] = set()
    while queue:
        dep, parent = queue.pop(0)
        if dep.is_marketplace:
            dep = marketplace(dep, parent)
        if dep.is_parent_repo_inheritance or dep.is_local:
            raise Decline("unproven dependency edge")
        node = DependencyNode(
            package=APMPackage(name=dep.get_display_name(), version="unknown"),
            dependency_ref=dep,
            depth=1 if parent is None else parent.depth + 1,
            parent=parent,
        )
        try:
            requirements.add(node)
        except ImmutableRequirementError:
            raise Decline("immutable requirement not proven by the lock") from None
        key = dep.get_resolution_key()
        if key in visited:
            continue
        visited.add(key)
        locked = lock.get_dependency(dep.get_unique_key())
        if locked is None:
            raise Decline("unlocked dependency edge")
        install_path = _install_path(project_root, locked)
        package_dir = copies.get(install_path, install_path)
        if not manifest_file(package_dir).is_file():
            continue
        try:
            package = APMPackage.from_apm_yml(manifest_file(package_dir), source_path=package_dir)
        except (OSError, ValueError):
            raise Decline("unreadable package manifest") from None
        queue.extend((child, node) for child in package.get_apm_dependencies())


def replayed_marketplace_edge(project_root: Path, lock: Any, root: Any) -> Callable:
    """A root marketplace declaration replays its lock row only, as the resolver decides:
    the drift owner, under the project's own ``marketplaces:`` map (origin binding)."""
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.drift import locked_marketplace_replay
    from apm_cli.install.diff_apply import Decline
    from apm_cli.marketplace.project_marketplaces import bind_project_marketplaces

    def replayed(dep: Any, parent: Any) -> Any:
        if parent is not None:
            # The resolver also requires a root declaration of its marketplace.
            raise Decline("transitive marketplace edge")
        modules = project_root / APM_MODULES_DIR
        declared = getattr(root, "marketplaces", None)
        with bind_project_marketplaces(declared):
            decision = locked_marketplace_replay(dep, lock, modules_dir=modules)
        if decision.reference is None:
            raise Decline(f"marketplace entry ({decision.reason})")
        return decision.reference

    return replayed
