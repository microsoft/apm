"""Cleanup orchestrator phase -- orphan and stale-file removal.

Routes **all** file-system deletions through the canonical security chokepoint
``apm_cli.integration.cleanup.remove_stale_deployed_files`` (PR #762) which
enforces three safety gates: ``validate_deploy_path``, directory rejection,
and fail-closed content-hash provenance.

Two distinct cleanup passes run in sequence:

**Block A -- Orphan cleanup**
    For every dependency in the *previous* lockfile whose key is NOT in
    ``ctx.intended_dep_keys``, deployed files not freshly claimed by an active
    package are removed. ``targets=None`` is passed deliberately so the helper
    validates against *all* ``KNOWN_TARGETS``, not just the active install's
    target set. ``--frozen`` never rewrites the lockfile, so it retains every
    orphan instead (files, checkout and claims) until a normal install.

**Block B -- Intra-package stale-file cleanup**
    For every dependency still in the manifest, files present in the old
    lockfile but absent from the fresh integration output are removed.
    Failed deletions are re-inserted into ``ctx.package_deployed_files`` so
    the downstream lockfile phase records the retained paths.

Originally extracted from ``commands/install.py``; later extended with
cross-package file protection for stale cleanup (#1831).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
from apm_cli.core.remediation import ORPHANED_PACKAGES_PRUNE, kept_note
from apm_cli.core.scope import is_user_scope
from apm_cli.drift import detect_stale_files
from apm_cli.install.deployed_paths import user_link_relpath
from apm_cli.integration.base_integrator import BaseIntegrator
from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from apm_cli.utils.paths import portable_relpath

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext
    from apm_cli.install.service import FrozenDisposition


def deployment_evidence(ctx: InstallContext) -> DeploymentEvidence:
    """Return this install's deletion evidence, built once from the prior lock (#3701).

    Receipts come from the installation-bound session; the render fallback
    replays ``ctx.existing_lockfile`` (the versions whose files may go), so
    every install deletion path shares one evidence owner.
    """
    evidence = getattr(ctx, "deployment_evidence", None)
    kept = getattr(ctx, "kept_deployed_values", frozenset())
    if isinstance(evidence, DeploymentEvidence):
        # Evidence may be built before integration finishes; the skip set is the run's latest.
        evidence.retain(kept)
    else:
        evidence = DeploymentEvidence.collect(
            ctx.project_root,
            user_scope=is_user_scope(getattr(ctx, "scope", None)),
            lockfile=ctx.existing_lockfile,
            lockfile_root=ctx.apm_dir,
            diagnostics=ctx.diagnostics,
            kept=kept,
        )
        ctx.deployment_evidence = evidence
    return evidence


def kept_prior_values(ctx: InstallContext, prior_files: list[str]) -> list[str]:
    """Return prior lock values this run skipped, kept or refused (#4230).

    The integrate phase's skip set reaches cleanup through one channel
    (``ctx.kept_deployed_values`` -> ``DeploymentEvidence.kept``). Such a
    value is never stale: it stays on disk and keeps its lock entry.
    """
    evidence = deployment_evidence(ctx)
    return [path for path in prior_files if evidence.kept(path)]


def rebuild_unreadable_released_record(ctx) -> None:
    """``apm install`` rebuilds an unreadable released-source record before cleanup."""
    from apm_cli.core.released_sources import load_released

    user_scope = is_user_scope(getattr(ctx, "scope", None))
    if load_released(ctx.project_root, user_scope=user_scope) is None:
        from apm_cli.integration.released_rebuild import rebuild_released_record

        rebuild_released_record(ctx.project_root, deployment_evidence(ctx), user_scope=user_scope)


def run(ctx: InstallContext) -> None:
    """Execute orphan cleanup and intra-package stale-file cleanup.

    Reads ``ctx.existing_lockfile``, ``ctx.intended_dep_keys``,
    ``ctx.package_deployed_files`` (mutated), ``ctx.diagnostics``,
    ``ctx.targets``, ``ctx.logger``, ``ctx.project_root``,
    ``ctx.only_packages``.
    """
    from apm_cli.install.service import InstallService

    frozen_disposition = InstallService.frozen_disposition(ctx)
    receipt_retirements: list[Path] = []
    from apm_cli.integration.protected_sources import forget_resolved_sources, note_resolved_sources

    resolved = note_resolved_sources(ctx)  # a new transitive local source counts (#6553)
    try:
        rebuild_unreadable_released_record(ctx)
        _run_cleanup(ctx, receipt_retirements, frozen_disposition=frozen_disposition)
    finally:
        forget_resolved_sources(resolved)
        from apm_cli.utils.path_security import close_preflight_link_pins

        close_preflight_link_pins()  # the -g link pins stale cleanup took (R-5720)
        DeploymentMaterializationSession.retire_removed(
            ctx.project_root,
            receipt_retirements,
            user_scope=is_user_scope(getattr(ctx, "scope", None)),
        )


def remove_unclaimed_receipted_files(ctx: InstallContext) -> None:
    """Run #3188's sweep, then name the retired hook entries' folders it kept (#6260)."""
    from apm_cli.install import unlocked_hook_entries

    _remove_unclaimed_receipted_files(ctx)
    unlocked_hook_entries.name_kept_folders(ctx)


def _remove_unclaimed_receipted_files(ctx: InstallContext) -> None:
    """Delete receipted files no current lock entry claims after a full install (#3188).

    Runs last, once the install deployed every package without an error.
    A narrowed (selected packages or skills, or ``--only``), frozen, dry or
    lockfile-only install, or one that started without a lockfile, keeps
    every file and receipt. Only the harnesses
    this install deploys (``ctx.targets``) are cleaned: a ``--target`` or
    ``targets:`` exclusion keeps the other harnesses' files.
    """
    from apm_cli.core.receipt_orphans import remove_receipt_orphans
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.overlay_policy import cleanup_withheld
    from apm_cli.install.phases.finalize import kept_overwrites_fail_install
    from apm_cli.install.service import InstallService

    diagnostics = ctx.diagnostics
    if (
        ctx.only_packages
        or ctx.skill_subset_from_cli
        or not ctx.install_mcp
        or ctx.dry_run
        or ctx.lockfile_only
        or InstallService.frozen_disposition(ctx).replay
        or diagnostics is None
        or diagnostics.error_count
        or diagnostics.has_critical_security
        or ctx.callback_failures
        or ctx.transitive_failures
        # A deferred MCP/LSP failure or a kept managed file fails the install later.
        or ctx.service_failure is not None
        or kept_overwrites_fail_install(ctx)
        # Started without apm.lock.yaml: no baseline, the install adopts what is there.
        or ctx.existing_lockfile is None
    ):
        return
    cleanup = remove_receipt_orphans(
        ctx.project_root,
        ctx.scope or InstallScope.PROJECT,
        LockFile.read(get_lockfile_path(ctx.apm_dir)),
        diagnostics=diagnostics,
        targets=ctx.targets,
        prior=ctx.existing_lockfile,
        # A member kept on disk unwritten (its folder kept for an edit) is still claimed (#7911).
        deployed=[
            *(value for values in ctx.package_deployed_files.values() for value in values),
            *(getattr(ctx, "kept_deployed_values", None) or ()),
        ],
        withheld=cleanup_withheld(ctx),
    )
    if ctx.logger:
        ctx.logger.receipt_orphan_cleanup(cleanup)


def _run_cleanup(
    ctx: InstallContext,
    receipt_retirements: list[Path],
    *,
    frozen_disposition: FrozenDisposition,
) -> None:
    """Collect canonical cleanup outcomes without per-package receipt publication."""
    existing_lockfile = ctx.existing_lockfile
    only_packages = ctx.only_packages
    intended_dep_keys = ctx.intended_dep_keys
    project_root = ctx.project_root
    _targets = ctx.targets
    diagnostics = ctx.diagnostics
    logger = ctx.logger
    user_scope = is_user_scope(getattr(ctx, "scope", None))
    package_deployed_files = ctx.package_deployed_files
    orphan_cleanup_retained = getattr(ctx, "orphan_cleanup_retained", None)
    if orphan_cleanup_retained is None:
        orphan_cleanup_retained = {}
        ctx.orphan_cleanup_retained = orphan_cleanup_retained
    package_cleanup_retained = getattr(ctx, "package_cleanup_retained", None)
    if package_cleanup_retained is None:
        package_cleanup_retained = {}
        ctx.package_cleanup_retained = package_cleanup_retained
    surviving_files: frozenset[str] = frozenset()
    # Partial installs retire only the selected packages' dropped descendants
    # (#3502); every other previous entry stays owned and untouched.
    partial_dropped = (
        frozenset(getattr(ctx, "partial_dropped_dep_keys", ())) if only_packages else frozenset()
    )
    # Owners this install keeps: the manifest intent, or for a partial install
    # every previous entry except the dropped descendants. The survivor
    # projection and the orphan owner both read this one intent.
    desired_owners: frozenset[str] = frozenset(intended_dep_keys or ())
    if existing_lockfile and only_packages:
        desired_owners = frozenset(
            set(existing_lockfile.dependencies)
            - partial_dropped  # architecture-authority-exempt: survivor intent input, not a removal predicate
        )
    if existing_lockfile or package_deployed_files:
        from apm_cli.install.manifest_reconcile import surviving_deployed_paths
        from apm_cli.install.phases.targets import declared_target_profiles

        # Without a prior lock the survivors are this run's claims (packages and
        # root-local content); they protect them when receipts stand in.
        surviving_files = surviving_deployed_paths(
            existing_lockfile or _run_local_basis(ctx),
            package_deployed_files,
            _targets or [],
            declared_target_profiles(ctx),
            desired_owners=desired_owners,
            failed_owners=frozenset(
                key
                for key in (existing_lockfile.dependencies if existing_lockfile else ())
                if diagnostics.count_for_package(key, "error") > 0
            ),
            user_scope=user_scope,
        )

    # ------------------------------------------------------------------
    # Orphan cleanup: remove deployed files for packages that were
    # removed from the manifest. This happens on every full install
    # (no only_packages), making apm install idempotent with the manifest.
    # A partial install treats only the selected packages' dropped
    # descendants as orphans.
    # Routed through remove_stale_deployed_files() so the same safety
    # gates -- including per-file content-hash provenance -- apply
    # uniformly with the intra-package stale path below.
    # ------------------------------------------------------------------
    if existing_lockfile and (not only_packages or partial_dropped):
        # The orphan owner decides from manifest intent (intended_dep_keys) --
        # NOT package_deployed_files.keys() (integration outcome). A transient
        # integration failure for a still-declared package would leave its key
        # absent from package_deployed_files; deriving orphans from the outcome
        # set would then misclassify it as removed and delete its previously
        # deployed files even though it is still in apm.yml. A partial install
        # passes only the selected packages' dropped descendants as candidates.
        decision = _orphan_decision(ctx, desired_owners, surviving_files, orphan_cleanup_retained)
        _orphan_results: list = []
        _orphan_deleted_targets: list = []
        # The declared set does not change during the pass: index it once.
        declared_markers = _declared_hook_markers(ctx)
        for _orphan_key in sorted(decision.candidate_keys):
            _orphan_dep = existing_lockfile.dependencies[_orphan_key]
            if frozen_disposition.retain_package_orphans:
                # Frozen never rewrites the lock, so an undeclared package keeps
                # its files, checkout and claims until a normal install (#3662).
                orphan_cleanup_retained[_orphan_key] = {
                    path: _orphan_dep.deployed_file_hashes.get(path)
                    for path in _orphan_dep.deployed_files
                }
                continue
            kept_scripts: set[str] = set()
            if not _retire_orphan_hooks(ctx, _orphan_dep, kept_scripts, declared_markers):
                # A hook config it could not rewrite keeps the row for a retry; a
                # script a kept hook entry still runs stays deployed and claimed (R94d).
                orphan_cleanup_retained.setdefault(_orphan_key, {}).update(
                    {path: _orphan_dep.deployed_file_hashes.get(path) for path in kept_scripts}
                )
            orphan_only_files = unclaimed_orphan_files(
                decision.removed_files[_orphan_key], kept_scripts
            )
            orphan_only_files = _keep_linked_orphan_legacy(
                ctx,
                user_scope,
                _orphan_key,
                _orphan_dep,
                orphan_only_files,
                orphan_cleanup_retained,
            )
            if not orphan_only_files:
                continue
            from apm_cli.install.overlay_pull_risk import cleanup_keeps

            keep = cleanup_keeps(project_root, list(orphan_only_files))  # t5a owner
            _orphan_result = remove_stale_deployed_files(
                [rel for rel in orphan_only_files if rel not in keep],
                project_root,
                dep_key=_orphan_key,
                # targets=None -> validate against all KNOWN_TARGETS, not
                # just the active install's targets. An orphan can have
                # files under a target the user is not currently running
                # (e.g. switched runtime since the dep was installed,
                # or scope mismatch). Restricting to _targets here would
                # leave those files behind. Pre-PR code handled this by
                # explicitly merging KNOWN_TARGETS; targets=None is the
                # cleaner equivalent.
                targets=None,
                diagnostics=diagnostics,
                # Install's carry-forward drops a claim the evidence disproves (#5865).
                evidence=deployment_evidence(ctx).dropping_disproved_claims(ctx.targets),
                recorded_hashes=dict(_orphan_dep.deployed_file_hashes),
                failed_path_retained=False,
                user_scope=user_scope,
                receipt_retirements=receipt_retirements,
            )
            _orphan_results.append(_orphan_result)
            _orphan_deleted_targets.extend(_orphan_result.deleted_targets)
            if _orphan_result.retained:
                # Merge: the kept hook scripts recorded above stay claimed too (R94d).
                orphan_cleanup_retained.setdefault(_orphan_key, {}).update(
                    {
                        path: _orphan_dep.deployed_file_hashes.get(path)
                        for path in _orphan_result.retained
                    }
                )
            # The cleanup owner already named each kept file once (R143).
        if _orphan_deleted_targets:
            BaseIntegrator.cleanup_empty_parents(_orphan_deleted_targets, project_root)
        if logger:
            logger.orphan_cleanup(_orphan_results)
            if frozen_disposition.retain_package_orphans and orphan_cleanup_retained:
                logger.frozen_orphans_kept(sorted(orphan_cleanup_retained))
        # Re-decide with the files cleanup could not delete: their packages
        # (and, for a partial install, their dropped ancestors) stay locked.
        settled = _orphan_decision(ctx, desired_owners, surviving_files, orphan_cleanup_retained)
        if partial_dropped:
            ctx.partial_pinned_dep_keys = settled.retained_keys
            _remove_dropped_package_dirs(ctx, settled)
        _trim_superseded_package_roots(ctx, settled)
    if not (
        only_packages
        or frozen_disposition.retain_package_orphans
        or getattr(ctx, "skill_subset_from_cli", None)
        or getattr(ctx, "dry_run", False)
        or getattr(ctx, "lockfile_only", False)
    ):
        from apm_cli.install import unlocked_hook_entries

        unlocked_hook_entries.remove(ctx)  # entries a pulled lock no longer accounts for (#6260)

    _cleanup_stale_files(
        ctx,
        receipt_retirements,
        surviving_files,
        package_cleanup_retained,
        frozen_disposition=frozen_disposition,
    )


def _cleanup_stale_files(
    ctx: InstallContext,
    receipt_retirements: list[Path],
    surviving_files: frozenset[str],
    package_cleanup_retained: dict,
    *,
    frozen_disposition: FrozenDisposition,
) -> None:
    """The stale-file half of :func:`_run_cleanup` (moved verbatim; complexity budget)."""
    existing_lockfile = ctx.existing_lockfile
    project_root = ctx.project_root
    _targets = ctx.targets
    diagnostics = ctx.diagnostics
    logger = ctx.logger
    user_scope = is_user_scope(getattr(ctx, "scope", None))
    package_deployed_files = ctx.package_deployed_files

    # ------------------------------------------------------------------
    # Stale-file cleanup: within each package still present in the
    # manifest, remove files that were in the previous lockfile's
    # deployed_files but are not in the fresh integration output.
    # Handles renames and intra-package file removals (issue #666).
    # Complements the package-level orphan cleanup above, which handles
    # packages that left the manifest entirely.
    # ------------------------------------------------------------------
    # A declared empty team preserves every prior team record (req-mf-030 (c)): only
    # the migration or the removal of its dependency deletes one, never a stale pass.
    from apm_cli.install import empty_team

    if package_deployed_files and not empty_team.declared(ctx):
        frozen_retained: list[str] = []
        for dep_key, new_deployed in package_deployed_files.items():
            # Skip packages whose integration reported errors this run --
            # a file that failed to re-deploy would look stale and get
            # wrongly deleted.
            if diagnostics.count_for_package(dep_key, "error") > 0:
                continue
            if dep_key in getattr(ctx, "native_carried_keys", ()):
                continue  # a held native plugin deployed nothing; its row stands (#6825)

            prev_dep = (
                existing_lockfile.get_dependency(dep_key) if existing_lockfile else None
            ) or _receipted_stand_in(ctx, dep_key)
            if not prev_dep:
                continue  # new package this install -- nothing stale yet
            stale = set(detect_stale_files(prev_dep.deployed_files, new_deployed))
            kept = kept_prior_values(ctx, prev_dep.deployed_files)
            if kept:
                stale -= set(kept)
                new_deployed.extend(path for path in kept if path not in new_deployed)
                package_cleanup_retained[dep_key] = {
                    **package_cleanup_retained.get(dep_key, {}),
                    **{path: prev_dep.deployed_file_hashes.get(path) for path in kept},
                }
            if stale and frozen_disposition.retain_stale_files:
                frozen_retained.extend(
                    _retain_frozen_stale(stale, new_deployed, prev_dep, dep_key, ctx)
                )
                continue
            if not stale:
                continue

            # Cross-package file protection (#1831): do not remove a file
            # that another currently-installed package still deploys.
            # package_deployed_files is integration outcome, not a security
            # boundary; content-hash provenance remains the deletion gate.
            other_deployed = surviving_files - set(new_deployed)
            protected = stale & other_deployed
            stale = stale - other_deployed
            if protected and logger:
                for protected_path in sorted(protected):
                    logger.verbose_detail(
                        kept_note(
                            f"stale file {protected_path} for {dep_key}",
                            "still in use by another package or target",
                        )
                    )

            if not stale:
                continue
            if user_scope:
                stale -= _keep_linked_user_legacy(ctx, stale, new_deployed, prev_dep, dep_key)
                if not stale:
                    continue

            if not user_scope:  # a personal output git tracks is never stale (t5a owner)
                from apm_cli.install.overlay_pull_risk import cleanup_keeps

                stale -= cleanup_keeps(project_root, sorted(stale))
                if not stale:
                    continue
            cleanup_result = remove_stale_deployed_files(
                stale,
                project_root,
                dep_key=dep_key,
                # `_targets or None` mirrors the pre-refactor behavior: when
                # no targets were resolved (e.g. unknown runtime), pass None
                # so the cleanup helper falls back to scanning all
                # KNOWN_TARGETS rather than skipping cleanup entirely.
                # The chokepoint at integration/cleanup.py applies its own
                # path-safety gates regardless of which target set is used.
                targets=_targets or None,
                diagnostics=diagnostics,
                # Install's carry-forward drops a claim the evidence disproves (#5865).
                evidence=deployment_evidence(ctx).dropping_disproved_claims(ctx.targets),
                recorded_hashes=dict(prev_dep.deployed_file_hashes),
                user_scope=user_scope,
                receipt_retirements=receipt_retirements,
                live_paths=surviving_files | set(new_deployed),
            )
            # Re-insert every non-deletion so the lockfile retains the
            # prior ownership claim for retry or user review.
            new_deployed.extend(
                path for path in cleanup_result.retained if path not in new_deployed
            )
            if cleanup_result.retained:
                # Merge: integrate may already keep this package's unproven files (#4360).
                package_cleanup_retained[dep_key] = package_cleanup_retained.get(dep_key, {}) | {
                    path: prev_dep.deployed_file_hashes.get(path)
                    for path in cleanup_result.retained
                }
            if cleanup_result.deleted_targets:
                BaseIntegrator.cleanup_empty_parents(cleanup_result.deleted_targets, project_root)
            if logger:
                for _aliased in cleanup_result.aliased:
                    logger.verbose_detail(
                        f"Renamed {_aliased} to the new letter case from {dep_key}"
                    )
                logger.stale_cleanup(dep_key, cleanup_result)
        if frozen_retained and logger:
            logger.frozen_stale_kept(sorted(frozen_retained))


def _keep_linked_user_legacy(
    ctx: InstallContext, stale: set[str], new_deployed: list[str], prev_dep, dep_key: str
) -> set[str]:
    """Keep stale -g paths in a legacy skill folder a link reaches (#6453).

    The user-scope reach of legacy retirement never deletes through a link: the
    folder is named once with its target (install/skill_path_migration.py owns the
    check and the line), and its paths keep their lock claim.
    """
    kept = linked_user_legacy_paths(ctx, stale)
    if kept:
        present = set(new_deployed)  # one set: no membership scan of the growing list
        new_deployed.extend(path for path in sorted(kept) if path not in present)
        ctx.package_cleanup_retained[dep_key] = ctx.package_cleanup_retained.get(dep_key, {}) | {
            path: prev_dep.deployed_file_hashes.get(path) for path in kept
        }
    return kept


def linked_user_legacy_paths(ctx: InstallContext, paths: set[str]) -> set[str]:
    """The -g *paths* in a legacy skill folder a link reaches: the one verdict (#6453)."""
    from apm_cli.install.skill_path_migration import _legacy_folder, linked_user_legacy_folders
    from apm_cli.integration.skill_layout import legacy_skill_roots, legacy_skill_split

    roots = legacy_skill_roots(user_scope=True)
    linked = linked_user_legacy_folders(ctx.project_root, paths)
    # The verdict keys each folder by the owner's POSIX spelling: one lookup per path
    # (a claim keeps its own spelling), never a scan of every linked folder.
    return {
        path
        for path in paths
        if legacy_skill_split(path, roots) is not None and _legacy_folder(path, roots) in linked
    }


def _keep_linked_orphan_legacy(
    ctx: InstallContext, user_scope: bool, key: str, dep, files: list[str], retained: dict
) -> list[str]:
    """An orphan's -g files in a linked legacy folder stay, claimed in *retained* (#6453).

    Returns the files orphan cleanup may still remove.
    """
    kept = linked_user_legacy_paths(ctx, set(files)) if user_scope and files else set()
    if kept:
        retained.setdefault(key, {}).update(
            {path: dep.deployed_file_hashes.get(path) for path in kept}
        )
    return [path for path in files if path not in kept]


def _retain_frozen_stale(
    stale: set[str], new_deployed: list[str], prev_dep, dep_key: str, ctx: InstallContext
) -> list[str]:
    """Keep locked files this version no longer renders: --frozen never rewrites the lock.

    Deleting them would leave apm.lock.yaml recording files missing from disk
    (an APM upgrade that drops a rendered file, e.g. #3939). They keep their
    lock claim until a normal install re-renders the package.
    """
    retained = sorted(stale)
    new_deployed.extend(path for path in retained if path not in new_deployed)
    ctx.package_cleanup_retained[dep_key] = ctx.package_cleanup_retained.get(dep_key, {}) | {
        path: prev_dep.deployed_file_hashes.get(path) for path in retained
    }
    return retained


def _run_local_basis(ctx: InstallContext) -> Any:
    """An empty prior lock carrying this run's root-local claims as survivors."""
    from apm_cli.deps.lockfile import LockFile

    return LockFile(local_deployed_files=list(getattr(ctx, "local_deployed_files", None) or ()))


@dataclass(frozen=True)
class _ReceiptedDeployment:
    """A package's prior deployment as this installation's receipts record it."""

    deployed_files: list[str]
    deployed_file_hashes: dict[str, str]


def _receipted_stand_in(ctx: InstallContext, dep_key: str) -> _ReceiptedDeployment | None:
    """Stand in for a prior lock record the lock does not hold (it was lost or regenerated).

    Only for a package whose executables this run's gate withholds: its
    deployment receipts here are the prior deployment, so a lost lock retires
    what the gate no longer deploys like a kept one; lockfile assembly
    reconciles the same record. A path this run skipped as an existing local
    file is never stale. Deletion stays gated by deployment evidence.
    """
    from apm_cli.security.executables import TRUST_DEPLOYED
    from apm_cli.utils.diagnostics import CATEGORY_COLLISION

    if getattr(ctx, "package_exec_status", {}).get(dep_key) in (None, TRUST_DEPLOYED):
        return None
    receipted = deployment_evidence(ctx).receipted_claims(dep_key, ctx.targets or ())
    skipped = {item.message for item in ctx.diagnostics.by_category().get(CATEGORY_COLLISION, ())}
    receipted = {path: digest for path, digest in receipted.items() if path not in skipped}
    if not receipted:
        return None
    stand_ins = getattr(ctx, "receipted_prior_deployments", None)
    if isinstance(stand_ins, dict):
        stand_ins[dep_key] = receipted
    return _ReceiptedDeployment(sorted(receipted), dict(receipted))


def _orphan_decision(
    ctx: InstallContext,
    desired_owners: frozenset[str],
    surviving_files: frozenset[str],
    retained: dict[str, dict[str, str | None]],
):
    """Ask the orphan owner for this install's package-removal decision."""
    from apm_cli.install.orphans import (
        DeploymentClaims,
        InstalledPaths,
        OrphanOperation,
        decide_orphan_removal,
    )

    graph = ctx.dependency_graph
    materialized = [*ctx.deps_to_install]
    if graph is not None:
        # Resolved graph references, not raw declarations: unresolved
        # marketplace entries have no install path of their own.
        materialized.extend(node.dependency_ref for node in graph.dependency_tree.nodes.values())
    apm_modules_dir = ctx.apm_modules_dir
    lockfile = ctx.existing_lockfile
    partial = bool(ctx.only_packages)
    return decide_orphan_removal(
        operation=OrphanOperation.TARGETED_INSTALL if partial else OrphanOperation.INSTALL,
        roots=(),
        candidate_universe=lockfile,
        installed_paths=(
            InstalledPaths(root=apm_modules_dir, packages=None)
            if isinstance(apm_modules_dir, Path)
            else None
        ),
        resolved_keys=None,
        # A partial install settles the resolve phase's decision: every
        # previous entry except the selected packages' dropped descendants.
        intended=desired_owners,
        materialized=materialized,
        reachability=None,
        retired_roots=(),
        deployment_claims=DeploymentClaims(live_files=surviving_files, retained=retained),
    )


def _orphan_hook_targets(ctx: InstallContext) -> list:
    """Hook targets an undeclared dependency may have merged into (#5057).

    The active targets plus every hook-capable target of this scope: a run
    narrowed by ``--target``, with or without ``targets:`` in apm.yml, still
    retires the entries in a runtime it skips. Retirement touches only
    entries carrying the dependency's own marker.
    """
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets

    return bundle_hook_cleanup_targets(
        ctx.targets or (), user_scope=is_user_scope(getattr(ctx, "scope", None))
    )


def _unsafe_hook_config(target, project_root: Path) -> str | None:
    """The merged hook config of *target* when its path is linked or escapes; else None."""
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import project_hook_config, target_user_scope
    from apm_cli.utils.path_security import followed_user_link, has_symlink_component

    config = _MERGE_HOOK_TARGETS.get(target.name)
    if config is None:
        return None
    json_path = project_root / target.root_dir / config.config_filename
    root = hook_cleanup_root(target, project_root)
    # User scope writes through a user's linked config, as merge does (#5578).
    project = project_hook_config(root, json_path, user_scope=target_user_scope(target))
    if not project and json_path.is_symlink():
        try:
            regular = json_path.resolve(strict=True).is_file()
        except (OSError, RuntimeError):
            regular = False
        # Never through a link to a FIFO, device or nothing, nor one -g does not follow
        # (into a package, apm_modules or APM's cache, or another user's).
        if not regular or not followed_user_link(json_path):
            return f"{target.root_dir}/{config.config_filename}"  # the path as configured
    checked = json_path if project else json_path.parent
    for path in (checked, json_path.parent / _APM_HOOKS_SIDECAR):
        if root is None or not path.is_relative_to(root) or has_symlink_component(root, path):
            return portable_relpath(json_path, project_root)
    return None


def _warn_kept_hook(ctx: InstallContext, dependency, subject: str, reason: str, step: str) -> None:
    key = dependency.get_unique_key()
    ctx.diagnostics.warn(kept_note(f"{subject} of {key}", reason, step), package=key)


def _declared_hook_markers(ctx: InstallContext) -> frozenset[str]:
    """The hook source markers of every dependency this install still deploys."""
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    markers = set()
    for dep in ctx.deps_to_install or ():
        try:
            markers.add(dependency_hook_source_marker(dep))
        except (AttributeError, TypeError, ValueError):
            continue
    return frozenset(markers)


def _retire_orphan_hooks(
    ctx: InstallContext,
    dependency,
    kept_scripts: set[str],
    declared_markers: frozenset[str] | None = None,
) -> bool:
    """Retire the merged hook entries APM recorded for an undeclared dependency (#5057).

    The hook owner removes only entries carrying the dependency's ownership
    marker, as ``apm uninstall`` does; an entry APM did not write stays, and
    one the user edited stays with a warning. A linked or escaping hook
    config is never read or written. Returns False when a config could not be
    retired, or an edited entry stays claimed, so the lock row stays for the
    next install to retry. *kept_scripts* gains the deployed scripts a kept
    entry still runs (R94d): they stay, so no entry runs a missing file.
    *declared_markers* are the still-declared dependencies' markers
    (``_declared_hook_markers``), computed once per pass.
    """
    from types import SimpleNamespace

    from apm_cli.integration._hook_dropped_targets import shared_edited_entry_lines
    from apm_cli.integration.hook_edited_notice import edited_entry_notice
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_ownership import (
        dependency_hook_source_marker,
        kept_entry_claims,
        restore_records,
    )

    apm_modules_dir = ctx.apm_modules_dir
    targets = _orphan_hook_targets(ctx)
    if not targets or not isinstance(apm_modules_dir, Path):
        return True
    try:
        ref = dependency.to_dependency_ref()
        package = SimpleNamespace(
            install_path=ref.get_install_path(apm_modules_dir), dependency_ref=ref
        )
        marker = dependency_hook_source_marker(ref)
        # A still-declared dependency that renders the same marker (the same
        # local package name moved to a new path) just wrote these entries in the
        # targets this run deployed; retire the old ones elsewhere (#5641, R158).
        if declared_markers is None:
            declared_markers = _declared_hook_markers(ctx)
        if marker in declared_markers:
            written = {target.name for target in ctx.targets or ()}
            targets = [target for target in targets if target.name not in written]
            if not targets:
                return True
    except (ValueError, TypeError) as exc:
        _warn_kept_hook(
            ctx,
            dependency,
            "hook entries",
            f"its install path could not be computed ({exc})",
            "Repair its lockfile entry; the next install retries the removal.",
        )
        return False
    project_root = ctx.project_root
    safe = []
    unsafe = []
    linked = []
    for target in targets:
        path = _unsafe_hook_config(target, project_root)
        (unsafe if path else safe).append(path or target)
        if path:
            linked.append(target)
    key = dependency.get_unique_key()
    claims = []
    for target in safe:
        # A config both install scopes use names the entry, never the file (R143a).
        shared = shared_edited_entry_lines(
            project_root, None, [target], user_scope=False, markers=frozenset({marker})
        )
        # The shared lines never name a moved entry; its own line still does (#7744).
        rest = edited_entry_notice(project_root, target, {marker}, key, moved_only=bool(shared))
        for notice in [*shared, *rest]:
            ctx.diagnostics.warn(notice, package=key)
        claims.append((target.name, kept_entry_claims(project_root, target, {marker})))
    integrator = HookIntegrator()
    stats = integrator.reconcile_package_target_restriction(package, project_root, safe)
    script_root = integrator._get_package_name(package, project_root)
    kept_scripts.update(
        _kept_orphan_scripts(
            project_root, safe, linked, script_root, marker, dependency.deployed_files
        )
    )
    failed_targets = set(stats.get("failed_targets", ()))
    for name, claim in claims:
        # Per target: a config that failed keeps its old sidecar, others keep theirs (R134).
        if claim and name not in failed_targets:
            restore_records(*claim)  # An edited entry stays claimed (R134).
    # Housekeeping keeps an unparseable user config byte-for-byte: one named [!] (#5596).
    from apm_cli.integration.user_config_reader import warn_refusals

    warn_refusals(stats, ctx.diagnostics, key)  # a hook record named once (1b)
    refused = set(stats.get("refused_paths") or ())
    failed = [*unsafe, *(path for path in stats["failed_paths"] if path not in refused)]
    for path in failed:
        _warn_kept_hook(
            ctx,
            dependency,
            f"hook entries in {path}",
            "the file could not be rewritten safely",
            "Repair the file or its linked parent; the next install retries the removal.",
        )
    # An edited entry keeps its claim, and its lock row with it, so the next
    # install names it again until it is removed or restored (R134).
    return (
        not failed
        and not refused
        and not kept_scripts
        and not any(claim for _name, claim in claims)
    )


def _kept_orphan_scripts(
    project_root: Path, safe, linked, script_root, marker, deployed, preview=False
) -> set[str]:
    """The undeclared package's scripts install keeps: the one decision run and preview share.

    A kept entry in a config APM reads still runs its scripts (R94d); a config
    APM will not read or rewrite (a link or an escape) keeps its entries, so it
    keeps every script of this package they may run, as an unreadable one does (R171b).
    """
    return _held_scripts(
        project_root, safe, script_root, marker, deployed, preview
    ) | _linked_config_scripts(linked, script_root, deployed)


def _linked_config_scripts(targets, script_root, deployed) -> set[str]:
    """The deployed scripts of *script_root* under each of *targets*' hook-scripts dirs."""
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    prefixes = tuple(
        f"{hook_scripts_parent(_MERGE_HOOK_TARGETS[t.name].target_key, t.root_dir)}{script_root}/"
        for t in targets
        if t.name in _MERGE_HOOK_TARGETS
    )
    return {str(path) for path in deployed or () if prefixes and str(path).startswith(prefixes)}


def unclaimed_orphan_files(removed, kept_scripts) -> list[str]:
    """The orphan's deployed files cleanup removes: all but the scripts a kept entry runs."""
    return [path for path in removed if path not in kept_scripts]


def _held_scripts(project_root: Path, targets, script_root, marker, deployed, preview=False):
    """The deployed scripts a kept hook entry still runs, as the lock records them (R94d)."""
    from apm_cli.integration.hook_merge_keeps import kept_script_claims

    held = set()
    for target in targets:
        result = kept_script_claims(
            project_root, target, script_root, {marker}, deployed, preview=preview
        )
        held.update(  # the logical path a -g user link deploys under, as recorded
            user_link_relpath(path, project_root) or portable_relpath(path, project_root)
            for path in result.target_paths
        )
    return held


def preview_held_scripts(lockfile, removed_files, project_root: Path, user_scope: bool) -> set:
    """The orphans' scripts a kept hook entry runs, which install keeps (R94d, --dry-run).

    The real orphan retirement's decision, read-only, before any entry is removed.
    """
    from apm_cli.install.local_bundle_hook_trust import bundle_hook_cleanup_targets
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    safe, linked = [], []
    for target in bundle_hook_cleanup_targets((), user_scope=user_scope):
        (linked if _unsafe_hook_config(target, project_root) else safe).append(target)
    held: set[str] = set()
    for key in removed_files:
        dependency = lockfile.dependencies.get(key)
        try:
            ref = dependency.to_dependency_ref()
            marker = dependency_hook_source_marker(ref)
            script_root = ref.get_install_path(Path("apm_modules")).name
        except (AttributeError, ValueError, TypeError):
            continue  # the real run keeps such a row and names it
        held |= _kept_orphan_scripts(
            project_root, safe, linked, script_root, marker, dependency.deployed_files, True
        )
    return held


def _remove_dropped_package_dirs(ctx: InstallContext, decision) -> None:
    """Remove dropped descendants' ``apm_modules`` copies the orphan owner released.

    The owner keeps a path still used by a resolved, retained, pinned or newly
    selected package; pinned entries keep their copy alongside their lock
    entry for the next install.
    """
    from apm_cli.utils.path_security import PathTraversalError, safe_rmtree

    apm_modules_dir = ctx.apm_modules_dir
    deleted: list[Path] = []
    from apm_cli.install.local_plugin_image import forget_normalized_image
    from apm_cli.integration.skill_discovery import forget_walk

    for relative in decision.removed_paths:
        package_dir = apm_modules_dir / relative
        if not package_dir.is_dir():
            continue
        try:
            forget_normalized_image(package_dir)  # its re-pass stamp (#5838)
            forget_walk(package_dir)
            safe_rmtree(package_dir, apm_modules_dir)
        except (OSError, PathTraversalError) as exc:
            ctx.diagnostics.warn(
                f"Could not remove dropped dependency copy apm_modules/{relative}: {exc}",
                detail=ORPHANED_PACKAGES_PRUNE.sentence(),
            )
            continue
        deleted.append(package_dir)
    if deleted:
        BaseIntegrator.cleanup_empty_parents(deleted, stop_at=apm_modules_dir)


def _trim_superseded_package_roots(ctx: InstallContext, decision) -> None:
    """Reduce a released package copy to the retained packages nested inside it.

    Switching ``owner/repo`` to ``path:`` dependencies on the same repository
    leaves the old whole-repository checkout as the parent of the new
    subdirectory installs (#2926). The orphan owner names each released root
    that still hosts retained subtrees and selects its unneeded entries --
    the state a fresh subdirectory install produces.
    """
    from apm_cli.utils.path_security import PathTraversalError, ensure_path_within, safe_rmtree

    apm_modules_dir = getattr(ctx, "apm_modules_dir", None)
    for root, hosted in decision.superseded_roots:
        root_dir = apm_modules_dir / root
        if not root_dir.is_dir() or root_dir.is_symlink():
            continue
        entries = _entries_leading_to(root_dir, apm_modules_dir, set(hosted))
        for orphan in decision.superseded_entries(entries):
            for entry in entries[orphan]:
                try:
                    if entry.is_dir() and not entry.is_symlink():
                        safe_rmtree(entry, apm_modules_dir)
                    else:
                        ensure_path_within(entry.parent, apm_modules_dir)
                        entry.unlink()
                except (OSError, PathTraversalError) as exc:
                    display = entry.relative_to(apm_modules_dir).as_posix()
                    ctx.diagnostics.warn(
                        f"Could not remove superseded content apm_modules/{display}: {exc}",
                        detail=ORPHANED_PACKAGES_PRUNE.sentence(),
                    )


def _entries_leading_to(
    directory: Path, apm_modules_dir: Path, hosted: set[str]
) -> dict[str, list[Path]]:
    """Group entries by case-folded relative path, descending only toward *hosted*.

    A case-sensitive filesystem can hold several entries per folded key
    (``README.md`` and ``readme.md``); each group keeps all of them.
    """
    entries: dict[str, list[Path]] = {}
    for child in sorted(directory.iterdir()):
        relative = child.relative_to(apm_modules_dir).as_posix().casefold()
        entries.setdefault(relative, []).append(child)
        if (
            child.is_dir()
            and not child.is_symlink()
            and relative not in hosted
            and any(path.startswith(f"{relative}/") for path in hosted)
        ):
            for key, group in _entries_leading_to(child, apm_modules_dir, hosted).items():
                entries.setdefault(key, []).extend(group)
    return entries
