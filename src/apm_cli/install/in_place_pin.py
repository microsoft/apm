"""Pin consented local packages in place through the install integrate owner (#6550).

``apm init --discover --apply`` records local skill folders that already sit
where a harness reads them. This module gives each one the lock row a later
``apm install`` would write, by running the one integrate owner
(:func:`~apm_cli.install.services.integrate_package_primitives`) for that
package and the harness that owns its folder only. The source is its own
destination, so the integrator takes its unchanged path and writes no bytes;
nothing is resolved, fetched or copied, and no other dependency is read.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _owning_targets(source: Path, project_root: Path) -> list[Any]:
    """The detected targets whose skill folder for this name is *source* itself."""
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.targets import active_targets

    resolved = source.resolve()
    return [
        target
        for target in active_targets(project_root, create_config=False)
        if target.supports("skills")
        and SkillIntegrator._target_skill_dir(target, project_root, source.name).resolve()
        == resolved
    ]


def pin_local_packages_in_place(project_root: Path, entries: Sequence[dict[str, Any]]) -> None:
    """Add a lock row per local *entry*, claimed in place, and save the lockfile.

    The caller holds the lifecycle lock and the ``INIT`` lockfile writer scope.
    """
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.utils.content_hash import compute_file_hash, compute_package_hash
    from apm_cli.utils.diagnostics import DiagnosticCollector

    from .drift import _build_package_info
    from .drift_replay_support import _make_integrators
    from .services import IntegratorBundle, integrate_package_primitives

    lock_path = get_lockfile_path(project_root)
    existing = LockFile.read(lock_path)
    lock = LockFile.read(lock_path) or LockFile()
    integrators = _make_integrators()
    skill = integrators["skill"]
    session = DeploymentMaterializationSession(project_root, InstallScope.PROJECT, existing)
    diagnostics = DiagnosticCollector()
    with skill.ownership_snapshot(materialization_session=session):
        for entry in entries:
            reference = DependencyReference.parse_from_dict(dict(entry))
            source = (project_root / reference.local_path).resolve()
            locked = LockedDependency.from_dependency_ref(
                reference, resolved_commit=None, depth=1, resolved_by=None
            )
            package_info = _build_package_info(locked, source)
            package = package_info.package
            locked.name = package.name
            locked.version = package.version
            locked.package_type = getattr(package_info.package_type, "value", None)
            locked.content_hash = compute_package_hash(source, framed=lock.framed_content_hashes)
            result = integrate_package_primitives(
                package_info,
                project_root,
                targets=_owning_targets(source, project_root),
                integrators=IntegratorBundle(**integrators),
                force=False,
                managed_files=set(),
                diagnostics=diagnostics,
                package_name=locked.get_unique_key(),
                scope=InstallScope.PROJECT,
                skill_subset=None,
            )
            deployed = list(result["deployed_files"])
            locked.deployed_files = deployed
            locked.deployed_file_hashes = {
                path: compute_file_hash(project_root / path)
                for path in deployed
                if (project_root / path).is_file()
            }
            lock.add_dependency(locked)
    lock.save(lock_path, existing_lockfile=existing)
