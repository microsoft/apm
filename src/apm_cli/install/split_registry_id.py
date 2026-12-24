"""Report a registry entry whose ``path:`` may be the end of a longer id (#7758).

APM 1.0.1 and earlier could rewrite ``id: acme/team/skills`` as ``id: acme/team``
plus ``path: skills``, which names another package. The entry alone cannot tell
that from a chosen sub-path; the registry can, when it serves the longer id too.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def _path_entries(manifest_path: Path) -> set[str]:
    """The keys of the ``id:`` entries of *manifest_path* that also hold a ``path:``."""
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.utils.yaml_io import load_yaml

    keys: set[str] = set()
    data = load_yaml(manifest_path) or {}
    for section in ("dependencies", "devDependencies"):
        for entry in (data.get(section) or {}).get("apm") or []:
            if isinstance(entry, dict) and "id" in entry and "path" in entry:
                keys.add(DependencyReference.parse_from_dict(entry).get_unique_key())
    return keys


def split_id_notices(package: Any, manifest_path: Path, *, user_scope: bool) -> list[str]:
    """One line per entry of *package* whose registry also serves ``<id>/<path>``."""
    from apm_cli.core.remediation import scoped_command
    from apm_cli.deps.registry.resolver import RegistryPackageResolver

    registries = package.registries or {}
    keys = _path_entries(manifest_path) if registries else set()
    if not keys:
        return []
    resolver = RegistryPackageResolver(registries)
    notices = []
    for dep in (*package.get_apm_dependencies(), *package.get_dev_apm_dependencies()):
        if dep.source != "registry" or dep.get_unique_key() not in keys:
            continue
        longer = f"{dep.repo_url}/{dep.virtual_path}"
        if resolver.serves_package(dep.registry_name, longer):
            notices.append(
                f"apm.yml entry 'id: {dep.repo_url}' with 'path: {dep.virtual_path}' installs "
                f"from the package '{dep.repo_url}', but registry '{dep.registry_name}' also "
                f"serves the package '{longer}'. If you mean that one, set 'id: {longer}' and "
                "remove 'path:' in apm.yml, then run "
                f"'{scoped_command('apm install', user_scope=user_scope)}'"
            )
    return notices


def warn_split_ids_on_install(ctx: InstallContext) -> None:
    """Print the notices of an install; they never change its outcome."""
    from apm_cli.core.scope import InstallScope, manifest_file

    if ctx.logger is None or ctx.apm_dir is None:
        return
    manifest_path = manifest_file(ctx.apm_dir)
    if manifest_path.is_file():
        user_scope = ctx.scope is InstallScope.USER
        for notice in split_id_notices(ctx.apm_package, manifest_path, user_scope=user_scope):
            ctx.logger.warning(notice)


def warn_split_ids_on_audit(project_root: Path) -> None:
    """Print the notices of an audit on stderr, which keeps its report clean."""
    from apm_cli.core.scope import is_user_workspace, manifest_file
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.utils.console import _rich_warning

    manifest_path = manifest_file(project_root)
    if not manifest_path.is_file():
        return
    try:
        package = APMPackage.from_apm_yml(manifest_path)
        notices = split_id_notices(
            package, manifest_path, user_scope=is_user_workspace(project_root)
        )
    except (OSError, ValueError):
        return  # the audit's own checks report an unusable manifest
    for notice in notices:
        _rich_warning(notice, symbol="warning", err=True)
