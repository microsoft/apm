"""Report a registry entry whose ``path:`` may be the end of a longer id (#7758).

APM 1.0.1 and earlier could rewrite ``id: acme/team/skills`` as ``id: acme/team``
plus ``path: skills``, which names another package. The entry alone cannot tell
that from a chosen sub-path; the registry can, when it serves the longer id too.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def _path_entries(manifest_path: Path) -> set[str]:
    """The keys of the ``id:`` entries of *manifest_path* that also hold a ``path:``."""
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.models.manifest_contract import interpreting_manifest
    from apm_cli.utils.yaml_io import load_yaml

    keys: set[str] = set()
    data = load_yaml(manifest_path) or {}
    with interpreting_manifest(data):
        for section in ("dependencies", "devDependencies"):
            for entry in (data.get(section) or {}).get("apm") or []:
                if not (isinstance(entry, dict) and "id" in entry and "path" in entry):
                    continue
                try:
                    keys.add(DependencyReference.parse_from_dict(entry).get_unique_key())
                except ValueError:
                    continue  # the manifest's own checks report it
    return keys


def split_id_notices(
    package: Any,
    manifest_path: Path,
    lock_dir: Path,
    *,
    user_scope: bool,
    policy_provider: Callable[[], Any],
) -> list[str]:
    """One line per entry of *package* whose registry also serves ``<id>/<path>``.

    Nothing is looked up when the blocking policy of *policy_provider* refuses the
    entry or the longer id.
    """
    from apm_cli.core.remediation import scoped_command
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.deps.registry.auth import dependency_ref_with_registry_name_from_lockfile
    from apm_cli.deps.registry.resolver import RegistryPackageResolver
    from apm_cli.policy.install_preflight import identity_policy_denial

    registries = package.registries or {}
    keys = _path_entries(manifest_path) if registries else set()
    if not keys:
        return []
    policy = policy_provider()
    if policy is not None and policy.enforcement != "block":
        policy = None
    # Without a default registry, the lock row names the one that serves an entry.
    locked = LockFile.read(get_lockfile_path(lock_dir))
    resolver = RegistryPackageResolver(registries)
    notices = []
    for dep in (*package.get_apm_dependencies(), *package.get_dev_apm_dependencies()):
        if dep.source != "registry" or dep.get_unique_key() not in keys:
            continue
        if identity_policy_denial(dep, policy) is not None:
            continue
        named = dep.registry_name is not None
        dep = dependency_ref_with_registry_name_from_lockfile(
            dep, registries, existing_lockfile=locked
        )
        longer = f"{dep.repo_url}/{dep.virtual_path}"
        # An id folds the casing a path keeps, so a deny can cover only the longer id.
        restored = replace(dep, repo_url=longer, virtual_path=None, is_virtual=False)
        if identity_policy_denial(restored, policy) is not None:
            continue
        if resolver.serves_package(dep.registry_name, longer):
            # The restored id may not match the lock row that names the registry.
            registry = "" if named else f" and 'registry: {dep.registry_name}'"
            notices.append(
                f"apm.yml entry 'id: {dep.repo_url}' with 'path: {dep.virtual_path}' installs "
                f"from the package '{dep.repo_url}', but registry '{dep.registry_name}' also "
                f"serves the package '{longer}'. If you mean that one, set 'id: {longer}'{registry} and "
                "remove 'path:' in apm.yml, then run "
                f"'{scoped_command('apm install', user_scope=user_scope)}'"
            )
    return notices


def warn_split_ids_on_install(ctx: InstallContext) -> None:
    """Print the notices of an install; they never change its outcome.

    ``--root`` moves the lockfile (``ctx.apm_dir``), not ``apm.yml``.
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path, manifest_root
    from apm_cli.policy.install_preflight import prefetch_identity_policy

    if ctx.logger is None or ctx.apm_dir is None:
        return
    manifest_path = get_manifest_path(ctx.scope or InstallScope.PROJECT)
    if manifest_path.is_file():
        user_scope = ctx.scope is InstallScope.USER
        policy_root = manifest_root(ctx.project_root, user_scope=user_scope)
        for notice in split_id_notices(
            ctx.apm_package,
            manifest_path,
            ctx.apm_dir,
            user_scope=user_scope,
            policy_provider=lambda: prefetch_identity_policy(policy_root, no_policy=ctx.no_policy),
        ):
            ctx.logger.warning(notice)


def warn_split_ids_on_audit(
    project_root: Path,
    policy_provider: Callable[[], Any] | None = None,
    *,
    no_policy: bool = False,
) -> None:
    """Print the notices of an audit on stderr, which keeps its report clean.

    *policy_provider* returns the policy ``audit --ci`` applies. When that policy
    cannot be used, nothing is looked up and the audit reports the policy problem.
    Without one, the org policy an install would discover applies.
    """
    from apm_cli.core.scope import is_user_workspace, manifest_file
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.install_preflight import prefetch_identity_policy
    from apm_cli.utils.console import _rich_warning

    manifest_path = manifest_file(project_root)
    if not manifest_path.is_file():
        return
    try:
        package = APMPackage.from_apm_yml(manifest_path)
        notices = split_id_notices(
            package,
            manifest_path,
            project_root,
            user_scope=is_user_workspace(project_root),
            policy_provider=policy_provider
            or (lambda: prefetch_identity_policy(project_root, no_policy=no_policy)),
        )
    except (OSError, ValueError, PolicyViolationError):
        return  # the audit's own checks report an unusable manifest
    for notice in notices:
        _rich_warning(notice, symbol="warning", err=True)
