"""Register scanned Codex-native bundles only after canonical persistence and audit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from apm_cli.codex_plugins.client import CodexNativeError
from apm_cli.codex_plugins.registrar import synchronize_codex_plugins
from apm_cli.copilot_plugins.registrar import candidates_from_lockfile
from apm_cli.core.remediation import CODEX_ADMISSION_STALE, CODEX_NATIVE_LOOSE_FILES
from apm_cli.core.scope import is_user_scope, manifest_root
from apm_cli.deps.lockfile import LockFile, get_lockfile_path

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def run(ctx: InstallContext) -> None:
    """Consume the shared locked-candidate authority, never derive another closure."""
    if ctx.dry_run or ctx.lockfile_only or ctx.apm_modules_dir is None:
        return
    saved = LockFile.read(get_lockfile_path(ctx.apm_dir))
    root = manifest_root(
        getattr(ctx, "source_root", None) or ctx.apm_dir,
        user_scope=is_user_scope(getattr(ctx, "scope", None)),
    )
    candidates = candidates_from_lockfile(saved, ctx.apm_modules_dir, manifest_root=root)
    retained = {candidate.dependency_key for candidate in candidates}
    if not set(ctx.codex_native_plugins).issubset(retained):
        raise CodexNativeError(
            "Codex admission no longer matches the saved executable/ownership state. "
            + CODEX_ADMISSION_STALE.sentence()
        )
    for key in sorted(ctx.codex_native_plugins):
        retained_files = ctx.package_deployed_files.get(key)
        if retained_files:
            raise CodexNativeError(
                f"Codex native migration for {key} has retained loose deployment files: "
                f"{', '.join(sorted(retained_files))}. Native registration was not changed. "
                + CODEX_NATIVE_LOOSE_FILES.sentence()
            )
    retained.difference_update(set(ctx.package_deployed_files) - set(ctx.codex_native_plugins))
    changed = synchronize_codex_plugins(
        list(ctx.codex_native_plugins.values()),
        modules_dir=ctx.apm_modules_dir,
        cwd=ctx.apm_dir,
        scope=ctx.scope,
        retained_keys=retained,
    )
    if changed and ctx.logger:
        ctx.logger.success(
            f"Reconciled {len(changed)} Codex native plugin registration(s) at user scope. "
            "New plugins stay disabled; activation and MCP authorization remain with Codex."
        )


def reconcile_retained(ctx: InstallContext) -> None:
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot
    from apm_cli.codex_plugins.registrar import (
        reconcile_prepared_snapshot,
        verify_codex_deployment,
    )
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal
    from apm_cli.install.service import InstallService

    key = ctx.retained_codex_key
    if key is None:
        return
    lock = LockFile.read(get_lockfile_path(ctx.apm_dir))
    modules = ctx.apm_modules_dir
    if key in ctx.retired_patch_keys and lock is not None and modules is not None:
        from apm_cli.install.source_helpers import retained_upstream_matches_lock

        row = lock.get_dependency(key)
        prior = ctx.existing_lockfile.dependencies[key]
        deployment = ctx.codex_native_plugins.get(key)
        if (
            row is None
            or row.patch is not None
            or row.deployed_files
            or deployment is None
            or row.content_hash != prior.content_hash
            or not retained_upstream_matches_lock(row, deployment.plugin.source_root, lockfile=lock)
        ):
            raise PatchEvidenceRefusal(f"{key}: missing verified upstream Codex deployment.")
        synchronize_codex_plugins(
            [deployment],
            modules_dir=modules,
            cwd=ctx.apm_dir,
            scope=ctx.scope,
            retained_keys={key},
            retiring_patch=prior.patch,
        )
        return
    if lock is None or modules is None or key not in lock.patch_evidence():
        raise PatchEvidenceRefusal(f"{key}: missing staged Codex patch evidence.")
    row = lock.dependencies[key]
    upstream = row.to_dependency_ref().get_install_path(modules)
    policy = getattr(ctx.policy_fetch, "policy", None)
    if InstallService.frozen_disposition(ctx).replay:
        verify_codex_deployment(modules, key, upstream, policy=policy)
        return
    prepared = prepare_codex_snapshot(
        key,
        upstream=upstream,
        prospective_lock=lock,
        effective_source=ctx.effective_patch_sources[key],
    )
    reconcile_prepared_snapshot(modules, ctx.apm_dir, ctx.scope, key, prepared)
