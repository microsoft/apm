"""Prepare resolved source inputs for the canonical install plan."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext
    from apm_cli.install.plan import UpdatePlan


def confirm_update_plan(
    ctx: InstallContext,
    lockfile: LockFile | None,
    plan_callback: Callable[[UpdatePlan], bool] | None,
) -> bool:
    """Gate an update before any download, deploy or cleanup side effect.

    Runs the caller's plan confirmation (``apm update``), then refuses an
    unwritable (symlinked) lockfile while the transaction is still a no-op
    (#3532, #4168). An update exists to rewrite the lockfile: even an
    unchanged dependency plan can change the deployment ledger (for example
    new targets), so an update refuses regardless of its plan. An install
    refuses when it adds or removes a dependency; an unchanged install still
    reads through it. Returns ``False`` when the caller
    declined the plan. A dependency of the selected graph, direct or
    transitive, that failed to resolve (a deleted local path) fails the update
    here, as install does, rather than being reported as current (#5463).
    """
    if plan_callback is not None:
        from apm_cli.install.outcome import (
            raise_selected_dependency_failure,
            selected_dependency_failed,
        )

        if selected_dependency_failed(ctx):
            raise_selected_dependency_failure(ctx)
        plan = build_resolved_update_plan(ctx, lockfile)
        plan = plan.with_primitive_changes(_primitive_changes(ctx, lockfile, plan))
        if not plan_callback(plan):
            return False
    from apm_cli.install.service import InstallService

    if (
        not ctx.apm_dir
        or InstallService.frozen_disposition(ctx).replay
        or ctx.dry_run
        or ctx.lockfile_only
    ):
        return True
    from apm_cli.deps.lockfile import get_lockfile_path, refuse_lockfile_before_mutation

    if lockfile is None:
        return True
    refuse_lockfile_before_mutation(
        lockfile,
        get_lockfile_path(ctx.apm_dir),
        would_mutate=writes_lockfile(ctx, lockfile, updating=plan_callback is not None),
    )
    return True


def writes_lockfile(ctx: InstallContext, lockfile: LockFile, *, updating: bool) -> bool:
    """Whether this install rewrites *lockfile* (#4168).

    An update rewrites it (even an unchanged plan can change the deployment
    ledger). An install without ``--update`` re-resolves locked dependencies
    to the same rows; adding or removing a dependency changes the lockfile.
    """
    if updating or ctx.update_refs:
        return True
    return any(
        entry.action in {"add", "remove"}
        for entry in build_resolved_update_plan(ctx, lockfile).entries
    )


def build_resolved_update_plan(ctx: InstallContext, lockfile: LockFile | None) -> UpdatePlan:
    """Supply validated, staged local package hashes to the pure plan owner.

    An update hashes each local copy as resolve made it, before validation
    normalizes it (the image install locks), so an edited local package is
    a planned change and an unchanged one is not (#5463).
    """
    from apm_cli.install.plan import build_update_plan
    from apm_cli.install.source_helpers import package_digests, record_package_digests

    for dependency in ctx.deps_to_install:
        if not dependency.is_local:
            continue
        key = dependency.get_unique_key()
        digests = ctx.local_copy_digests.get(key)
        if digests is None and dependency.replacement is not None:
            digests = package_digests(ctx, dependency.get_install_path(ctx.apm_modules_dir))
        if digests is not None:
            record_package_digests(ctx, key, digests)
    from apm_cli.install.pipeline_entry import verified_marketplace_sources

    plan = build_update_plan(
        lockfile,
        ctx.deps_to_install,
        complete_resolved_dep_keys=ctx.update_plan_complete_dep_keys if ctx.only_packages else None,
        resolved_content_hashes=ctx.package_hashes,
        verified_sources=verified_marketplace_sources(ctx),
    )
    if lockfile is None:
        return plan
    from dataclasses import replace

    from apm_cli.install.frozen_selection import frozen_selection_changes

    # The resolved, merged selections, as ``--frozen`` compares them (#7507).
    changes = tuple(frozen_selection_changes(ctx.deps_to_install, lockfile))
    return replace(plan, selection_changes=changes)


def _primitive_changes(ctx: InstallContext, lockfile: LockFile | None, plan: UpdatePlan) -> dict:
    """Index each moved dependency's old and new copy for the plan (#6331).

    Resolve already fetched the new copy into ``apm_modules`` and kept the
    copy it replaced until commit or rollback, so nothing is fetched here:
    one tree walk per moved package per side. The old copy counts only when
    it matches the hash the lock records (the install's own check); a missing
    or differing copy falls back to the lockfile rows, by name.
    """
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.plan import diff_primitives
    from apm_cli.install.primitive_index import package_primitive_index
    from apm_cli.lens.apm_layers import recorded_primitive_names

    moved = {entry.dep_key for entry in plan.entries if entry.action == "update"}
    if not moved or lockfile is None or ctx.apm_modules_dir is None:
        return {}
    staging = getattr(getattr(ctx, "transaction", None), "resolution", None)
    from apm_cli.core.scope import is_user_scope

    user_scope = ctx.scope is not None and is_user_scope(ctx.scope)
    changes = {}
    for dependency in ctx.deps_to_install:
        key = dependency.get_unique_key()
        locked = lockfile.dependencies.get(key)
        if key not in moved or locked is None:
            continue
        path = dependency.get_install_path(ctx.apm_modules_dir)
        if staging is not None and not _replaced(staging, path):
            # Resolve kept the locked copy (a revision pin's dry run fetches no
            # new revision), so there is no new copy to compare: claim nothing.
            continue
        prior = staging.prior_copy(path) if staging is not None else None
        if prior is not None and not _matches_lock(prior, locked):
            prior = None

        # Each side under its own selection: the lock row's for the old copy, and
        # the one deployment applies (effective_dependency_selection) for the new.
        new_subset = effective_dependency_selection(dependency, ctx, package_root=path).skill_subset

        old_names = {
            ("prompt" if kind == "command" else kind, name)
            for kind, name in recorded_primitive_names(locked.deployed_files, user_scope=user_scope)
            if kind != "canvas"
        }
        old_index = (
            package_primitive_index(prior, path.name, locked.skill_subset, locked.skill_paths)
            if prior is not None
            else None
        )
        new_index = package_primitive_index(path, path.name, new_subset)
        changes[key] = diff_primitives(old_index, new_index, old_names)
    return changes


def _replaced(staging, path) -> bool:
    """Whether resolve staged *path* in this run: O(1), from the staging session itself."""
    try:
        return staging.owns_path(path)
    except Exception:
        return True  # unknown: compare, never skip a real change


def _matches_lock(package_root, locked) -> bool:
    """Whether the replaced copy is the one the lock records: the install's hash check."""
    from apm_cli.deps.carried_license import verify_locked_package

    expected = getattr(locked, "content_hash", None)
    if not expected:
        return False
    try:
        return verify_locked_package(
            package_root,
            expected,
            getattr(locked, "carried_licenses", ()) or (),
            framed=getattr(locked, "content_hash_framed", True),
        )
    except OSError:
        return False
