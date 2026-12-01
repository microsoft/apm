"""The one owner of uninstall's post-removal MCP server set (#5602 review, #5593).

Cleanup and the pre-write preflight both read :func:`stale_mcp_plan`, so a
config the preflight lets through is never one cleanup then refuses, and a
server a survivor or the root manifest (dev included) keeps is never refused.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.integration.mcp_integrator import MCPIntegrator


@dataclass(frozen=True)
class McpStalePlan:
    """Managed servers, the ones survivors keep, and the stale rest cleanup removes."""

    managed: frozenset[str]
    kept: frozenset[str]
    stale: frozenset[str]
    view: Any


def stale_mcp_plan(
    apm_package,
    lockfile,
    old_mcp_servers,
    *,
    modules_dir: Path,
    deploy_root: Path,
    user_scope: bool,
    logger=None,
    preview: bool = False,
) -> McpStalePlan | None:
    """The post-removal MCP plan for *lockfile* (its rows are the survivors).

    ``None`` when APM manages no MCP server. A survivor the current gates no
    longer allow loses its servers, as on install (#4446): MCP admission parks
    a denied, revoked or changed server, and an org-denied dependency keeps none.
    A *preview* (the pre-write preflight) reads a legacy ``approvals.yml``
    without migrating it, so it writes nothing.
    """
    from apm_cli.install.exec_gate import gate_retirements
    from apm_cli.integration.mcp_config_view import CurrentMcpConfigView
    from apm_cli.security.trust import McpAdmission

    from .mcp_survivors import surviving_package_keys

    managed = set(old_mcp_servers or ())
    if lockfile is not None:
        managed.update(getattr(lockfile, "mcp_servers", ()) or ())
        ownership = getattr(lockfile, "mcp_target_servers", {}) or {}
        if isinstance(ownership, dict):
            for servers in ownership.values():
                managed.update(servers or ())
    if not managed:
        return None
    retirements = gate_retirements(
        lockfile,
        modules_dir,
        apm_package,
        deploy_root,
        user_scope=user_scope,
        migrate_user_legacy=not preview,  # a preview writes nothing (I5, #5699 review)
    )
    denied = retirements.denied_packages if retirements is not None else {}
    view = CurrentMcpConfigView.derive(
        apm_package,
        lockfile,
        modules_dir,
        admission=McpAdmission.for_project(
            deploy_root, user_scope=user_scope, migrate_user_legacy=not preview
        ),
        logger=logger,
        active_package_keys=surviving_package_keys(
            lockfile, apm_package, modules_dir, denied, logger
        ),
    )
    # Uninstall never admits a server: only previously managed servers survive.
    # Local-bundle servers stay with their bundle, not the uninstalled package.
    kept = (MCPIntegrator.get_server_names(view.dependencies) | view.bundle_owned) & managed
    return McpStalePlan(frozenset(managed), frozenset(kept), frozenset(managed - kept), view)


def uninstall_mcp_plan(
    deploy_root: Path, manifest_path: Path, lockfile, removed_keys, *, user_scope: bool
) -> McpStalePlan | None:
    """:func:`stale_mcp_plan` for this uninstall, read-only, before any write.

    The lock rows of *removed_keys* are dropped from a copy, as the removal
    drops them before cleanup; nothing is logged (cleanup reports). Raises
    when the state cannot be read, so the caller fails closed.
    """
    from apm_cli.core.scope import InstallScope, get_modules_dir
    from apm_cli.models.apm_package import APMPackage

    survivors = copy.copy(lockfile)
    removed = set(removed_keys)
    survivors.dependencies = {
        key: row for key, row in lockfile.dependencies.items() if key not in removed
    }
    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    return stale_mcp_plan(
        APMPackage.from_apm_yml(manifest_path),
        survivors,
        lockfile.mcp_servers,
        modules_dir=get_modules_dir(scope),
        deploy_root=deploy_root,
        user_scope=user_scope,
        preview=True,
    )
