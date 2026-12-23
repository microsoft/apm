"""APM uninstall command CLI."""

import builtins
import contextlib
import sys
import traceback
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click

from apm_cli.commands.uninstall.cli_steps import (
    _cleanup_stale_lsp,
    _enter_manifest_host_scope,
    _enter_user_link_policy,
    _pin_recorded_links,
    _pop_lock_rows,
    _refuse_moved_user_root,
    _refuse_unwritable_lockfile,
    _with_orphans,
)
from apm_cli.commands.uninstall.local_reanchor import (
    _plan_reanchor_or_exit as _plan_reanchor_or_exit,
)
from apm_cli.commands.uninstall.local_reanchor import (
    _refuse_unverifiable_local_survivors as _refuse_unverifiable_local_survivors,
)
from apm_cli.commands.uninstall.still_needed import (
    _NO_STILL_NEEDED_REPAIR,
    _split_removals,
    _StillNeededRepair,
)
from apm_cli.commands.uninstall.still_needed import (
    _locked_parent_label as _locked_parent_label,
)
from apm_cli.core.remediation import (
    CLAUDE_PLUGIN_REGISTRATION_STALE,
    INTEGRATIONS_UNSYNCED,
    INTEGRATIONS_UNSYNCED_AFTER,
    LOCKFILE_STATE_UNRECONCILED,
    LOCKFILE_UNMANAGED_PATHS,
    MCP_ENTRY_STALE,
    PROJECT_MANIFEST_MISSING,
    UNINSTALL_LOCK_UNSAVED,
    UNINSTALL_LOCK_UNSAVED_GLOBAL,
)
from apm_cli.deps.lockfile import lockfile_parent_identity as lockfile_parent_identity

from ...codex_plugins.client import CodexNativeError
from ...constants import APM_YML_FILENAME
from ...core.command_logger import CommandLogger
from ...deps.lockfile_generator import require_current_cli
from ...deps.lockfile_write_authority import (
    LockfileWriter,
    flush_lockfile_writes,
    lockfile_writer,
    remove_lockfile,
)
from ...hook_contract import HookContractError
from ...install.errors import PolicyViolationError
from ...install.helpers.gitattributes import keeps_generated_marking
from ...install.locking import serialized_lifecycle
from ...install.phases.finalize import hint_compile_after_removal, snapshot_compile_inputs
from ...models.apm_package import APMPackage
from ...models.dependency.selection import manifest_declarations_of
from ...utils.path_security import PathTraversalError, foreign_link_refusal
from .engine import (
    IntegrationCleanupOutcome,
    LocalSurvivorRefreshError,
    MCPUninstallCleanupError,
    _cleanup_staged_local_refreshes,
    _cleanup_stale_mcp,
    _cleanup_transitive_orphans,
    _count_noun,
    _dependency_lifecycle_label,
    _dependency_public_label,
    _dry_run_uninstall,
    _preflight_uninstall_survivors,
    _progress_once,
    _project_transitive_orphans,
    _remove_packages_from_disk,
    _removed_lock_key,
    _stage_shared_local_survivors,
    _sync_integrations_after_uninstall,
    _validate_uninstall_packages,
    gate_retired_hook_survivors,
    manifest_dependency_entries,
    project_shrunk_selections,
    retire_dropped_approvals,
)
from .engine_support import warn_released_only
from .hook_absence import absence_proven, held_hook_scripts, root_identity
from .hook_keeps import defer_unrecorded_hook_keeps as _defer_hook_keeps
from .local_bundle import uninstall_selected_local_bundles
from .local_reanchor import (
    _UNSAVED_LOCK,
    _abort_unsaved_reanchor,
    _move_reanchored_dirs,
    _refuse_reanchor_refresh,
    _rename_reanchored_receipts,
    _undo_reanchor,
    discard_set_aside_copies,
)
from .manifest_commit import (
    bind_to_lock_commit,
    drop_unbound_edit,
    drops_unbound_manifest,
    stage_manifest,
)
from .profile_scope import report_selected_profile_packages as _report_selected_profile_packages
from .selection_shrink import (
    _shrink_surviving_selections,
    shrink_retired_paths,
    uninstall_evidence_refusals,
    uninstall_unvalidated_paths,
)


def _uninstall_summary(
    removed_count: int, retained_count: int, orphan_count: int, still_needed_count: int = 0
) -> str:
    """Return the final summary, counting each package once."""
    summary = f"removed {_count_noun(removed_count, 'package')}"
    if orphan_count:
        orphans = _count_noun(
            orphan_count,
            "orphaned transitive dependency",
            "orphaned transitive dependencies",
        )
        summary += f" and {orphans}"
    if retained_count:
        retained = _count_noun(retained_count, "package")
        summary += f"; removed {retained} from the selected profile only"
    if still_needed_count:
        kept = _count_noun(still_needed_count, "declaration")
        summary += f"; removed {kept} whose package another dependency still needs"
    return summary


def _report_consented_deletions(logger: CommandLogger, claims: Iterable[str]) -> None:
    """Name each file ``--trust-lockfile`` consent deleted, with its basis (req-lk-024)."""
    for claim in claims:
        logger.progress(f"Deleted {claim} (matched its apm.lock.yaml hash; --trust-lockfile)")


def _manifest_declarations_to_drop(declarations: list, packages_to_remove: list) -> list:
    """Return every apm.yml declaration of *packages_to_remove* (#3693, #4749).

    Still-needed packages are dropped from the manifest too, so the caller
    passes them alongside the packages that are uninstalled for real.
    """
    return list(manifest_declarations_of(declarations, packages_to_remove))


def _cleanup_state_unless_reanchor_refreshes(lockfile, removed_keys, refreshed, repair, logger):
    """Snapshot the files cleanup may touch; a re-anchor refuses any survivor refresh first."""
    _refuse_reanchor_refresh(repair, refreshed, logger)
    if not lockfile:
        return set(), {}
    return _collect_deployed_cleanup_state(lockfile, removed_keys | refreshed)


def _reparent_still_needed(lockfile, repair: _StillNeededRepair) -> bool:
    """Give every affected row the parent, depth and dev status install records."""
    updated = False
    # Dev status comes only from ``repair.dev``: a partial walk proves
    # production paths, never their absence.
    for key, (parent, local_path) in repair.parents.items():
        kept = lockfile.get_dependency(key)
        if kept is None:
            continue
        if kept.resolved_by != parent:
            kept.resolved_by = parent
            updated = True
        if local_path is not None and kept.local_path != local_path:
            kept.local_path = local_path
            updated = True
    for key in repair.roots:
        kept = lockfile.get_dependency(key)
        # The removed declaration's own request goes; surviving parents' stay.
        if kept is not None and kept.replacement is not None:
            updated |= kept.replacement.drop_root_requests()
    for field_name, values in (("depth", repair.depths), ("is_dev", repair.dev)):
        for key, value in values.items():
            kept = lockfile.get_dependency(key)
            if kept is not None and getattr(kept, field_name) != value:
                setattr(kept, field_name, value)
                updated = True
    if repair.reanchor:
        # Re-key still-needed local rows to the identity install records (#4889).
        from .local_reanchor import apply_local_reanchor

        updated |= apply_local_reanchor(lockfile, repair.reanchor, repair.dev)
    return updated


def _surviving_declarations(current_deps: list, packages_to_remove: list) -> list:
    """Declarations apm.yml keeps once every removed declaration goes."""
    surviving = list(current_deps)
    for declaration in manifest_declarations_of(current_deps, packages_to_remove):
        surviving.remove(declaration)
    return surviving


def _still_needed_summary(
    selections: tuple[list, list, list],
    orphan_removed: int,
    repair: _StillNeededRepair,
    lockfile,
    logger,
) -> str:
    """Report still-needed packages and return the final uninstall summary."""
    removed, retained, still_needed = selections
    _report_still_needed_packages(still_needed, repair, lockfile, logger, dry_run=False)
    return _uninstall_summary(len(removed), len(retained), orphan_removed, len(still_needed))


def _report_still_needed_packages(
    still_needed: list,
    repair: _StillNeededRepair,
    lockfile,
    logger: CommandLogger,
    *,
    dry_run: bool,
) -> None:
    """Explain why a removed declaration's package stays installed."""
    for package in still_needed:
        label = _dependency_public_label(package)
        parent = repair.parents.get(_removed_lock_key(package, lockfile), (None,))[0]
        needed_by = f"{parent} still depends on it" if parent else "another dependency needs it"
        if dry_run:
            logger.progress(
                f"Dry run: Would remove {label} from apm.yml only; it stays installed "
                f"because {needed_by}"
            )
        else:
            logger.progress(f"{label} stays installed because {needed_by}")


def _report_complete_once_committed(logger: CommandLogger, line: str) -> None:
    """Print the success *line* only once the lockfile commit lands: a failed or
    discarded commit never claims the uninstall is complete (#6966)."""
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit

    after_lockfile_commit(lambda: logger.success(line))


def _report_uninstall_outcome(
    logger: CommandLogger,
    summary: str,
    integration_cleanup: IntegrationCleanupOutcome,
    integration_cleanup_error: Exception | None,
    mcp_cleanup_error: Exception | None,
    lsp_cleanup_error: Exception | None,
    consented_deletions: Iterable[str] = (),
    *,
    lock_saved: bool = True,
) -> bool:
    """Render the final summary and return whether cleanup was incomplete.

    A reported package failure leaves the uninstall incomplete, so the command
    exits non-zero instead of claiming success (#4703); so does any MCP cleanup
    error, whatever its type (#7111).
    """
    _report_consented_deletions(logger, consented_deletions)
    # Cleanup evidence warnings (#3701) name kept files before the outcome.
    logger.render_summary()
    integration_incomplete = not integration_cleanup.complete
    diagnostics = getattr(logger, "diagnostics", None)
    package_failures = (
        diagnostics.failed_package_count if diagnostics is not None else 0
    ) + integration_cleanup.package_failures
    if not lock_saved:  # a lock save that failed before its commit is no success (#6966)
        logger.error("Uninstall incomplete: apm.lock.yaml was not updated (see above).")
    elif package_failures:
        noun = "package" if package_failures == 1 else "packages"
        logger.error(f"Uninstall incomplete: {package_failures} {noun} failed (see above).")
    elif mcp_cleanup_error is None and lsp_cleanup_error is None and not integration_incomplete:
        if integration_cleanup_error is None:
            _report_complete_once_committed(logger, f"Uninstall complete: {summary}")
        else:
            logger.warning("Package removal finished, but integration cleanup is incomplete.")
    elif integration_incomplete:
        logger.warning("Package removal finished, but managed hook cleanup is incomplete.")
    return (
        not lock_saved
        or package_failures > 0
        or mcp_cleanup_error is not None
        or lsp_cleanup_error is not None
        or integration_incomplete
        or integration_cleanup_error is not None
    )


def _snapshot_compile_inputs(deploy_root, manifest_path, modules_dir, scope):
    """Snapshot compile-input instructions for the project-scope compile hint."""
    from ...core.scope import InstallScope
    from ...models.apm_package import package_target_selection

    if scope is not InstallScope.PROJECT:
        return None
    manifest_target = None
    with contextlib.suppress(Exception):
        manifest_target = package_target_selection(APMPackage.from_apm_yml(manifest_path))
    return snapshot_compile_inputs(deploy_root, manifest_target, modules_dir)


def _collect_deployed_cleanup_state(
    lockfile,
    dependency_keys: set[str],
) -> tuple[set[str], dict[str, str]]:
    """Snapshot selected deployment paths and hashes before lockfile mutation.

    Unless the project-local owner (``.``) is selected, paths it still holds
    (local content and local bundles) are not cleanup claims: uninstall keeps
    them on disk, as the lockfile keeps recording them (#4703).
    """
    from ...core.deployment_ledger import DeploymentLedgerCodec
    from ...deps.lockfile import _SELF_KEY
    from ...integration.base_integrator import BaseIntegrator

    snapshot = DeploymentLedgerCodec.cleanup_snapshot(lockfile, dependency_keys)
    paths = BaseIntegrator.normalize_managed_files(snapshot.paths) or set()
    hashes = snapshot.hashes
    if _SELF_KEY not in dependency_keys:
        held = BaseIntegrator.normalize_managed_files(set(lockfile.local_deployed_files)) or set()
        paths -= held
        hashes = {
            path: value for path, value in hashes.items() if path.replace("\\", "/") not in held
        }
    return paths, hashes


@dataclass(frozen=True)
class _LockPersistence:
    """Outcome of the survivor lock save that gates native reconciliation."""

    saved: bool
    # The owners the lock installed before this command: only theirs retire (G4).
    before: frozenset[str] | None = None


def _report_mcp_cleanup_failure(
    cleanup_error: Exception, logger: CommandLogger, path_remedy: str, config_remedy: str
) -> None:
    """Name an MCP cleanup failure after the package was removed, with its recovery."""
    recovery = ""
    if isinstance(cleanup_error, PathTraversalError):
        recovery = f" {path_remedy} The package was already removed from apm.yml."
    elif isinstance(cleanup_error, MCPUninstallCleanupError):
        # A kept entry's refusal already names its one remedy (#4864 R-U).
        recovery = ("" if cleanup_error.remedied else f" {config_remedy}") + (
            " Lock ownership was retained."
        )
    logger.error(
        "Uninstall incomplete: package removal completed, but MCP cleanup failed: "
        f"{cleanup_error}{recovery}"
    )
    logger.verbose_detail(traceback.format_exc().rstrip())


def _persist_uninstall_lockfile(
    lockfile,
    lockfile_path,
    logger: CommandLogger,
    integration_cleanup: IntegrationCleanupOutcome,
    *,
    keep_empty: bool = True,
) -> _LockPersistence:
    """Bind actual survivor writes only after final lock persistence succeeds.

    With ``keep_empty``, the last package's removal leaves an empty lock instead
    of none: an interrupted native cleanup retries from authoritative survivors,
    and a teammate's pull keeps a baseline to clean up against (#3188).
    """
    from ...deps.lockfile import LockfileSymlinkError, ensure_lockfile_writable
    from ...deps.lockfile_write_authority import persist_retired_lockfile
    from ...install.overlay_pull_risk import personal_state_present
    from ...install.overlay_state import committed_live_owners
    from ...install.overlay_state_file import OverlayStateUnreadable
    from .lockfile_state import lockfile_kept

    root = lockfile_path.parent  # the owners installed before: only theirs retire (G4)
    try:  # never blocks the lock save: an unreadable record is named by the retirement
        before = committed_live_owners(root) if personal_state_present(root) else None
    except (OverlayStateUnreadable, OSError):
        before = None
    try:
        if lockfile_kept(lockfile, keep_empty=keep_empty):
            persist_retired_lockfile(lockfile, lockfile_path)
        else:
            ensure_lockfile_writable(lockfile_path)
            remove_lockfile(lockfile_path)
        bind_to_lock_commit(logger)  # apm.yml goes to disk with this lockfile (#6966)
        # Survivors are durable before native registrations change.
        flush_lockfile_writes()
    except LockfileSymlinkError:
        raise
    except Exception:
        drop_unbound_edit()  # no lockfile was staged: apm.yml stays as it was
        remedy = (
            UNINSTALL_LOCK_UNSAVED_GLOBAL if _user_lock(lockfile_path) else UNINSTALL_LOCK_UNSAVED
        )
        logger.warning(
            "Failed to update lockfile -- it may be out of sync with uninstalled packages. "
            f"{remedy.sentence()}"
        )
        saved = False
    else:
        if integration_cleanup.materialization_session is not None:
            integration_cleanup.materialization_session.bind_committed_claims(lockfile)
        saved = True
    return _LockPersistence(saved=saved, before=None if before is None else frozenset(before))


def _retire_personal_outputs(lockfile, lockfile_path, logger: CommandLogger, before=None) -> None:
    """A removed package's personal-harness files go too (#5955 S4); edits are kept."""
    from ...install.overlay_retire import retire_uninstalled
    from ...install.overlay_state_file import OverlayStateUnreadable, name_unreadable
    from ...install.post_commit_state import unfailing_state_write

    try:
        notes = unfailing_state_write(
            lockfile_path.parent,
            lambda: retire_uninstalled(
                lockfile_path.parent,
                lockfile,
                before=before,
                named=logger.progress,
                noted=logger.warning,
            ),
            logger,
            what="this clone's personal file records",
            after="APM will retry on the next command",
        )
    except OverlayStateUnreadable as error:  # nothing is proven APM's: every file stays
        name_unreadable(error, logger.warning)
        return
    for note in notes or ():
        logger.warning(note)


def _retire_personal_after_commit(
    lockfile, lockfile_path, logger: CommandLogger, before=None
) -> bool:
    """Retire personal copies once the survivor lock is committed, outside every rollback
    (I7, FU-6853b): a failure is named and fails the command; the uninstall stands."""
    try:
        _retire_personal_outputs(lockfile, lockfile_path, logger, before)
    except Exception as exc:
        logger.warning(
            f"The uninstall is saved, but removing your personal harness files failed: {exc}. "
            "Run the install again to retry."
        )
        return False
    return True


def _hold_native_registration(native_before, logger: CommandLogger) -> None:
    """Report that Claude ownership waits for a durable survivor lock."""
    if native_before:
        logger.warning(
            "Claude native plugin registrations were left unchanged because the lockfile "
            f"update did not complete. {CLAUDE_PLUGIN_REGISTRATION_STALE.sentence()}"
        )


def _persist_in_reanchor_transaction(
    lockfile, lockfile_path, logger, integration_cleanup, repair
) -> _LockPersistence:
    """Persist survivors; post-commit binding is part of a re-anchor's transaction (#4889)."""
    try:
        return _persist_uninstall_lockfile(lockfile, lockfile_path, logger, integration_cleanup)
    except Exception:
        _abort_unsaved_reanchor(repair, logger)
        raise


def _persist_reanchored_lockfile(
    lockfile, lockfile_path, logger, integration_cleanup, moved, modules_dir, repair
):
    """Persist the lock in the re-anchor transaction; any failure also moves the dirs back.

    :func:`_persist_in_reanchor_transaction` restores apm.yml and the lock (#4889);
    the directories the re-anchor moved go back with them (#4999).
    """
    try:
        return _persist_in_reanchor_transaction(
            lockfile, lockfile_path, logger, integration_cleanup, repair
        )
    except BaseException as exc:
        _undo_reanchor(exc, moved, modules_dir, repair, logger)
        raise


def _persist_lock_then_resync_native(
    *,
    lock_changed: bool,
    persist_allowed: bool,
    lockfile,
    lockfile_path,
    logger: CommandLogger,
    integration_cleanup: IntegrationCleanupOutcome,
    deploy_root,
    modules_dir,
    scope,
    native_before,
    still_needed_repairs=_NO_STILL_NEEDED_REPAIR,
) -> bool:
    """Persist survivors, converge native registrations, then drop an empty lock.

    Returns False when the survivor lock save failed: the uninstall is incomplete.

    An empty last-package lock stays on disk until Claude native cleanup
    converges, so an interrupted removal can retry from authoritative survivors.
    Native state never runs ahead of the lock: a withheld or failed required
    save leaves registrations unchanged; an unchanged lock still reconciles.
    """
    saved = None
    moved = ()
    if not (lock_changed and persist_allowed):
        bind_to_lock_commit(logger)  # no lockfile to commit: apm.yml is written now
    if lock_changed and persist_allowed:
        moved = _move_reanchored_dirs(still_needed_repairs, modules_dir, logger)
        saved = _persist_reanchored_lockfile(
            lockfile,
            lockfile_path,
            logger,
            integration_cleanup,
            moved,
            modules_dir,
            still_needed_repairs,
        )
    if lock_changed and (saved is None or not saved.saved):
        _hold_native_registration(native_before, logger)
        if moved:
            # Roll back first, then one combined report of anything left (#4999).
            _undo_reanchor(_UNSAVED_LOCK, moved, modules_dir, still_needed_repairs, logger)
        _abort_unsaved_reanchor(still_needed_repairs, logger)
        return saved is None
    try:
        _rename_reanchored_receipts(still_needed_repairs, lockfile_path, deploy_root, scope, logger)
    except BaseException as exc:
        _undo_reanchor(exc, moved, modules_dir, still_needed_repairs, logger)
        raise
    discard_set_aside_copies(moved, modules_dir, logger)
    retired = saved is None or _retire_personal_after_commit(
        lockfile, lockfile_path, logger, saved.before
    )
    _resync_native_registration_after_uninstall(
        deploy_root=deploy_root,
        modules_dir=modules_dir,
        scope=scope,
        lockfile=lockfile,
        logger=logger,
        native_before=native_before,
        lockfile_path=lockfile_path,
    )
    if not retired:
        sys.exit(1)
    return True


def _user_lock(lockfile_path) -> bool:
    """*lockfile_path* is the user-scope lockfile: its remedy is ``apm install -g``."""
    from ...core.scope import InstallScope, get_lockfile_dir

    return Path(lockfile_path).parent.resolve() == get_lockfile_dir(InstallScope.USER).resolve()


def _preflight_uninstall_writes(
    surviving_deps,
    deploy_root,
    manifest_path,
    scope,
    logger,
    *,
    dry_run,
    lockfile,
    removed_keys,
    kept_paths=frozenset(),
    packages=(),
    trust_lockfile=False,
):
    """Refuse before the first write; return the survivors' trust context (#4185).

    Uninstall refuses out-of-project paths before any change, and survivor
    re-integration needs the org-policy trust map; either refusal stops the
    command while apm.yml, the lockfile and deployed files are untouched.
    """
    from ...core.scope import InstallScope
    from ...integration.hook_shared_scope import refuse_unreadable_shared_lockfile
    from ...integration.user_root_paths import refuse_shared_root_for_cleanup
    from ...security.executables import resolve_project_exec_allow_map
    from .recorded_targets import cleanup_target_names, refuse_refused_hook_cleanup

    user_scope = scope is InstallScope.USER
    refusal_scope = {"user_scope": user_scope, "packages": packages, "dry_run": dry_run}
    refusal_scope |= {"kept_paths": kept_paths, "trust_lockfile": trust_lockfile}  # (#5677)
    # One owner names every refused config, a non-regular one included (R1).
    refuse_refused_hook_cleanup(  # dry run included (#5593)
        deploy_root, manifest_path, lockfile, removed_keys, logger, **refusal_scope
    )
    # The targets cleanup touches, dropped ones included (R149); a non-regular,
    # linked or unparseable config is named by refuse_refused_hook_cleanup above,
    # the one owner (R1), on those same targets.
    names = cleanup_target_names(
        deploy_root, manifest_path, lockfile, user_scope=user_scope, removed_keys=removed_keys
    )
    refuse_shared_root_for_cleanup(names, user_scope=user_scope)  # #7543
    if dry_run:
        return (None, False)
    _refuse_unvalidated_paths(lockfile, removed_keys, deploy_root, scope, logger, kept_paths)
    if refuse_unreadable_shared_lockfile(deploy_root, logger, user_scope=user_scope, targets=names):
        sys.exit(1)
    if not surviving_deps:
        if user_scope:
            _refuse_unusable_user_policy_source(deploy_root, logger)
        return (None, False)
    try:
        apm_package = APMPackage.from_apm_yml(manifest_path)
    except Exception:
        return (None, False)
    try:
        allow_map = resolve_project_exec_allow_map(
            deploy_root, apm_package, user_scope=scope is InstallScope.USER, logger=logger
        )
    except PolicyViolationError as exc:
        logger.error(str(exc))
        logger.progress("Resolve the org policy issue above and retry; no APM writes were made.")
        sys.exit(1)
    return (allow_map, True)


def _refuse_unusable_user_policy_source(deploy_root, logger) -> None:
    """A -g uninstall that keeps no package still enforces the policy-source key (#3703).

    Survivor trust resolves the policy only when a package survives; the
    selected source must still load before the first removal, or nothing changes.
    """
    from ...core.scope import manifest_root
    from ...policy.outcome_routing import resolve_trust_policy
    from ...policy.selected_source import scope_selected_source

    if scope_selected_source(user_scope=True) is None:
        return
    try:
        resolve_trust_policy(manifest_root(deploy_root, user_scope=True), logger=logger)
    except PolicyViolationError as exc:
        logger.error(str(exc))
        logger.progress("Resolve the org policy issue above and retry; no APM writes were made.")
        sys.exit(1)


def _user_policy_preflight(scope, deploy_root, logger):
    """The -g policy-source preflight a plain uninstall runs, for the local-bundle path."""
    from ...core.scope import is_user_scope

    if not is_user_scope(scope):
        return None
    return lambda: _refuse_unusable_user_policy_source(deploy_root, logger)


def _refuse_unvalidated_paths(
    lockfile, dependency_keys, deploy_root, scope, logger, kept_paths=frozenset()
) -> None:
    """Refuse out-of-project paths before any change.

    Each path this uninstall removes goes through the deploy-path gate the
    cleanup uses; rows another profile keeps on disk are not removed.
    """
    from ...core.scope import InstallScope

    if refusal := _pin_recorded_links(
        lockfile, dependency_keys, deploy_root, kept_paths, user_scope=scope is InstallScope.USER
    ):
        logger.error(f"Uninstall stopped: {refusal} No APM writes were made.")  # named once
        sys.exit(1)
    rejected = uninstall_unvalidated_paths(
        lockfile,
        dependency_keys,
        deploy_root,
        user_scope=scope is InstallScope.USER,
        kept_paths=kept_paths,
    )
    if not rejected:
        return
    if refusal := foreign_link_refusal(Path(deploy_root) / path for path in rejected):
        logger.error(f"Uninstall stopped: {refusal} No APM writes were made.")  # named once
        sys.exit(1)
    _refuse_moved_user_root(rejected, logger, user_scope=scope is InstallScope.USER)
    logger.error("Uninstall stopped: apm.lock.yaml records paths APM does not manage:")
    for path in rejected:
        logger.error(f"  - {path}")
    logger.progress(
        "Restore apm.lock.yaml from version control or "
        f"{LOCKFILE_UNMANAGED_PATHS.clause()}; no APM writes were made."
    )
    sys.exit(1)


def _sync_integrations_for_manifest(
    *,
    manifest_path,
    deploy_root,
    all_deployed_files,
    logger,
    user_scope: bool,
    lockfile,
    modules_dir,
    deployed_file_hashes,
    default_counts,
    evidence,
    excluded_survivor_keys=frozenset(),
    executable_context=(None, False),
) -> tuple[IntegrationCleanupOutcome, Exception | None]:
    """Run post-uninstall integration cleanup when the manifest is parseable."""
    default_outcome = IntegrationCleanupOutcome(
        counts=default_counts,
        deployed_files={},
        failed_paths=[],
        error_count=0,
    )
    try:
        apm_package = APMPackage.from_apm_yml(manifest_path)
    except Exception as manifest_err:
        logger.warning("Integration cleanup did not finish.")
        logger.warning(INTEGRATIONS_UNSYNCED.sentence())
        logger.verbose_detail(
            f"Integration cleanup skipped: {type(manifest_err).__name__}: {manifest_err}"
        )
        return default_outcome, None

    try:
        return (
            _sync_integrations_after_uninstall(
                apm_package,
                deploy_root,
                all_deployed_files,
                logger,
                user_scope=user_scope,
                lockfile=lockfile,
                modules_dir=modules_dir,
                deployed_file_hashes=deployed_file_hashes,
                excluded_survivor_keys=excluded_survivor_keys,
                evidence=evidence,
                executable_context=executable_context,
            ),
            None,
        )
    except Exception as sync_err:
        logger.warning("Integration cleanup did not finish.")
        if isinstance(sync_err, HookContractError):
            # The survivor preflight refused before any hook settings changed;
            # 'apm install' would refuse the same package until it is migrated.
            logger.warning(str(sync_err))
            logger.warning(
                INTEGRATIONS_UNSYNCED_AFTER.bind(fix="migrate the package above").sentence()
            )
        elif isinstance(sync_err, PolicyViolationError):
            logger.warning(str(sync_err))
            logger.warning(
                INTEGRATIONS_UNSYNCED_AFTER.bind(
                    fix="resolve the org policy issue above"
                ).sentence()
            )
        elif isinstance(sync_err, PathTraversalError):
            logger.warning(str(sync_err))
            logger.warning(INTEGRATIONS_UNSYNCED.sentence())
        else:
            logger.warning(INTEGRATIONS_UNSYNCED.sentence())
        logger.verbose_detail(f"Integration cleanup failed: {type(sync_err).__name__}: {sync_err}")
        logger.verbose_detail(traceback.format_exc().rstrip())
        return default_outcome, sync_err


def _prepare_dependency_sections(data: dict) -> tuple[bool, list, list, list]:
    """Ensure dependency sections exist and return their mutable list views.

    A null section (``devDependencies:`` with no value) counts as absent,
    as the audit's manifest projection reads it (#4570).
    """
    if data.get("dependencies") is None:
        data["dependencies"] = {}
    if data["dependencies"].get("apm") is None:
        data["dependencies"]["apm"] = []
    had_dev_section = data.get("devDependencies") is not None
    if not had_dev_section:
        data["devDependencies"] = {}
    if data["devDependencies"].get("apm") is None:
        data["devDependencies"]["apm"] = []
    prod_deps = data["dependencies"]["apm"] or []
    dev_deps = data["devDependencies"]["apm"] or []
    return had_dev_section, prod_deps, dev_deps, manifest_dependency_entries(data)


def _retain_failed_claims(
    lockfile, removed_rows: dict, sync: tuple, removed_hashes: dict, roots: tuple, logger
) -> bool:
    """Restore claims sync could not remove (#4851); return whether the lock may persist.

    *sync* is ``(integration_cleanup, integration_cleanup_error)``. A sync that
    aborted (a path-safety refusal, for one) reports no per-path result, so
    every removed path keeps its claim unless its absence is proven safely.
    *roots* is ``(deploy_root, project_root, root_pin)``; *root_pin* is the
    deploy root's identity before uninstall changed anything.
    """
    integration_cleanup, sync_error = sync
    deploy_root, project_root, root_pin = roots
    failed = list(integration_cleanup.failed_paths)
    if sync_error is not None:
        failed.extend(
            path
            for row in removed_rows.values()
            for path in row.deployed_files
            if not absence_proven(Path(deploy_root), path, pinned=root_pin)
        )
    if not removed_rows or not failed:
        return True
    from .lockfile_state import retain_failed_claims

    try:
        retain_failed_claims(lockfile, removed_rows, failed, removed_hashes, Path(project_root))
    except Exception as state_err:
        logger.warning(
            f"Lockfile state could not be reconciled. {LOCKFILE_STATE_UNRECONCILED.sentence()}"
        )
        logger.verbose_detail(f"Lockfile reconciliation error: {state_err}")
        return False
    return True


def _consent_kept_claims(consent_kept, blocking=frozenset()) -> tuple[set[str], set[str]]:
    """The claims ``--trust-lockfile`` keeps, one spelling each, and every ancestor
    directory holding one (#4295). A *blocking* (failed or rejected) path is never
    waived. Shared by uninstall's preflight and its post-removal stop."""
    from ...integration.cleanup import _claim_key

    kept = {_claim_key(path) for path in consent_kept} - set(blocking)
    # Every ancestor directory of a kept file, built once: lookups stay O(1).
    dirs = {
        "/".join(parts[:index])
        for parts in (path.split("/") for path in kept)
        for index in range(1, len(parts))
    }
    return kept, dirs


def _abort_if_retained_target_cleanup_paths(
    outcome: Any,
    lockfile: Any,
    lockfile_path: Any,
    logger: Any,
    consent_kept=frozenset(),
    evidence: Any = None,
) -> None:
    """Stop before ownership release when owned target files remain.

    Files already removed are dropped from the lockfile so it records exactly
    what is still on disk; apm.yml keeps the package for the retry (#3656).
    Files ``--trust-lockfile`` kept for lack of evidence (at preflight or at
    the deletion recheck), and the skill directories holding them, do not stop
    the uninstall (#4295); its deletions are named first, before any exit. A
    path cleanup failed on or its safety gates rejected always stops it (#4815).
    """
    from ...integration.cleanup import _claim_key

    if evidence is not None:
        _report_consented_deletions(logger, evidence.take_consented_deletions())
        consent_kept = consent_kept | evidence.kept_under_consent()
    rejected = getattr(outcome, "rejected_paths", {})
    # Only evidence-based retention is waived; a failed or rejected path stays.
    blocking = {_claim_key(path) for path in (*getattr(outcome, "failed_paths", ()), *rejected)}
    consent_kept, kept_dirs = _consent_kept_claims(consent_kept, blocking)
    outcome.retained_paths -= {
        path
        for path in outcome.retained_paths
        if (key := _claim_key(path)) not in blocking and (key in consent_kept or key in kept_dirs)
    }
    if not outcome.retained_paths:
        return
    # Name why each file was kept (#3701) before stopping.
    logger.render_summary()
    outcome.apply_to(lockfile)
    try:
        lockfile.write(lockfile_path)
        flush_lockfile_writes()
        lock_state = "apm.lock.yaml now records only the files still on disk"
    except OSError as exc:
        lock_state = f"apm.lock.yaml could not be updated ({exc}) and may list removed files"
    logger.error(
        "Uninstall could not remove tracked target files; apm.yml still declares the "
        f"package and {lock_state}. Package directories may already have been removed."
    )
    from ...integration.cleanup import refused_link_names

    links = refused_link_names()
    for path in sorted(outcome.retained_paths):
        key = path.rstrip("/")
        if any(key == link or key.startswith(f"{link}/") for link in links):
            continue  # its refused link is named once above (R-198u, B-LS2)
        reason = rejected.get(path)
        logger.error(f"  - {path}: refused, {reason}" if reason else f"  - {path}")
    logger.error("Resolve or remove the listed files, then retry uninstall.")
    sys.exit(1)


def _uninstall_deletion_evidence(
    lockfile, lockfile_path, deploy_root, cleanup_keys, logger, *, user_scope: bool, shrunk=None
):
    """Collect deletion evidence and render it before package sources go (#3701).

    Files a shrinking survivor selection retires are prepared too (#4313).
    """
    from ...integration.cleanup import DeploymentEvidence

    evidence = DeploymentEvidence.collect(
        deploy_root,
        user_scope=user_scope,
        lockfile=lockfile,
        lockfile_root=lockfile_path.parent,
        diagnostics=logger.diagnostics,
        # Not an integrating install: nothing was kept this run.
        kept=(),
    )
    if lockfile:
        evidence.prepare(
            [
                *(
                    path
                    for key in cleanup_keys
                    if key in lockfile.dependencies
                    for path in lockfile.dependencies[key].deployed_files
                ),
                *sorted(shrink_retired_paths(lockfile, shrunk or {})),
            ]
        )
    return evidence


def _refuse_uninstall_without_evidence(
    evidence,
    lockfile,
    cleanup_keys: set[str],
    preserved_values,
    staged_refreshes,
    modules_dir,
    logger: CommandLogger,
    *,
    user_scope: bool,
    shrunk=None,
    trust_lockfile: bool = False,
    packages: tuple[str, ...] = (),
) -> frozenset[str]:
    """Refuse before any change when a file uninstall would delete lacks evidence.

    A lockfile hash alone never authorizes deleting a deployed file
    (req-lk-024, #3701). Checked before package sources, apm.yml or
    apm.lock.yaml change, so a refusal leaves all of them as they were.
    Files a shrinking survivor selection (*shrunk*) retires count too (#4313).
    With *trust_lockfile* (consent already given to *evidence*) nothing is
    refused: the files still lacking evidence are returned and kept (#4295).
    """
    from ...integration.cleanup import refusal_reason, uninstall_evidence_remedies

    if not lockfile or (not cleanup_keys and not shrunk):
        return frozenset()
    refused = uninstall_evidence_refusals(
        evidence, lockfile, cleanup_keys, shrunk=shrunk, preserved=preserved_values
    )
    if not refused or trust_lockfile:
        return frozenset(claim for claim, _ in refused)
    _cleanup_staged_local_refreshes(staged_refreshes, modules_dir)
    logger.render_summary()
    # Only the refused files: another profile's rows are kept, never "no longer managed".
    _refuse_moved_user_root([claim for claim, _ in refused], logger, user_scope=user_scope)
    logger.error(
        "Uninstall refused: deleting these tracked files needs deployment evidence that "
        "APM wrote them. Nothing was removed; apm.yml and apm.lock.yaml were not changed."
    )
    deletable = evidence.consent_preview(claim for claim, _ in refused)
    for claim, verdict in refused:
        under_flag = (
            "--trust-lockfile would delete it"
            if claim in deletable
            else "kept even with --trust-lockfile"
        )
        logger.error(f"  - {claim}: {refusal_reason(verdict)}; {under_flag}")
    for remedy in uninstall_evidence_remedies(
        user_scope=user_scope,
        trust_lockfile=bool(deletable),
        packages=packages,
        denied_hooks=(lockfile, [claim for claim, _ in refused]),
    ):
        logger.error(remedy)
    sys.exit(1)


def _uninstall_evidence_preflight(
    lockfile,
    lockfile_path,
    deploy_root,
    cleanup_keys,
    preserved_values,
    staged_refreshes,
    removal,
    logger: CommandLogger,
    *,
    user_scope: bool,
    trust_lockfile: bool = False,
    packages: tuple[str, ...] = (),
):
    """Collect deletion evidence, then refuse before any change when it is missing.

    *removal* is ``(packages_to_remove, modules_dir, apm_yml_path)``; survivor
    selections the uninstall shrinks retire files too (#4313). Returns the
    evidence and, under ``--trust-lockfile``, the files it keeps (#4295).
    """
    packages_to_remove, modules_dir, apm_yml_path = removal
    shrunk = project_shrunk_selections(lockfile, packages_to_remove, modules_dir, apm_yml_path)
    evidence = _uninstall_deletion_evidence(
        lockfile,
        lockfile_path,
        deploy_root,
        cleanup_keys,
        logger,
        user_scope=user_scope,
        shrunk=shrunk,
    )
    if trust_lockfile:
        evidence.consent_to_lockfile_hashes()
    consent_kept = _refuse_uninstall_without_evidence(
        evidence,
        lockfile,
        cleanup_keys,
        preserved_values,
        staged_refreshes,
        modules_dir,
        logger,
        user_scope=user_scope,
        shrunk=shrunk,
        trust_lockfile=trust_lockfile,
        packages=packages,
    )
    _refuse_unproven_cleanup(
        lockfile, cleanup_keys, (shrunk, preserved_values), consent_kept | evidence.kept_under_consent(),
        deploy_root, logger, staged=(staged_refreshes, modules_dir), user_scope=user_scope,
    )  # fmt: skip
    return evidence, consent_kept


def _refuse_unproven_cleanup(
    lockfile, cleanup_keys, selection, consent_kept, deploy_root, logger: CommandLogger, *,
    staged, user_scope: bool,
) -> None:  # fmt: skip
    """Refuse before any change when cleanup could only keep a file it would retire (I7).

    The files are the ones uninstall deletes (:func:`uninstall_deletion_candidates`),
    less what ``--trust-lockfile`` keeps (:func:`_consent_kept_claims`); the verdict
    is cleanup's own (:func:`protected_sources.unproven_paths`).
    """
    from ...integration.cleanup import _claim_key
    from ...integration.protected_sources import unproven_paths
    from .selection_shrink import uninstall_deletion_candidates

    shrunk, preserved = selection
    candidates = uninstall_deletion_candidates(
        lockfile, cleanup_keys, shrunk=shrunk, preserved=preserved
    )
    kept, kept_dirs = _consent_kept_claims(consent_kept)
    retiring = [path for path in candidates if _claim_key(path) not in kept | kept_dirs]
    unproven = unproven_paths(deploy_root, retiring, user_scope, logger.diagnostics)
    if not unproven:
        return
    _cleanup_staged_local_refreshes(*staged)
    logger.render_summary()
    logger.error(
        "Uninstall refused: cleanup cannot prove these tracked files lie outside a local "
        "source. Nothing was removed; apm.yml and apm.lock.yaml were not changed."
    )
    for path in unproven:
        logger.error(f"  - {path}")
    sys.exit(1)


def _report_package_removal_failure(
    logger: CommandLogger,
    error: OSError | PathTraversalError | LocalSurvivorRefreshError | CodexNativeError,
    *,
    user_scope: bool,
) -> None:
    """Explain recoverable metadata without promising filesystem rollback."""
    if isinstance(error, CodexNativeError):
        logger.error(
            f"Codex native removal incomplete: {error} "
            "APM package files, declarations, and lockfile ownership were retained. "
            "Resolve the native error and retry the same uninstall command."
        )
        return
    recovery = "apm install --global" if user_scope else "apm install"
    failure = (
        "shared-slot refresh failed"
        if isinstance(error, LocalSurvivorRefreshError)
        else "package deletion failed"
    )
    cause = (
        "Resolve the unsafe package path"
        if isinstance(error, PathTraversalError)
        else "Resolve the filesystem error"
    )
    logger.error(
        f"Uninstall incomplete: {failure}. "
        "apm.yml and lockfile ownership were retained; some package files "
        f"may already have been removed. {cause} and "
        f"retry the same uninstall command, or run '{recovery}' to restore "
        "the declared packages. Run with --verbose for detailed diagnostics."
    )
    logger.verbose_detail(traceback.format_exc().rstrip())


def _split_selected_profile_packages(
    packages_to_remove: list, lockfile, *, user_scope: bool
) -> tuple[list, list]:
    """Split requested packages into full removals and selected-profile removals.

    A package still deployed to another Claude/Hermes/Codex profile is removed
    only from the selected profile and stays declared (#3425).
    """
    if not user_scope or not lockfile:
        return packages_to_remove, []
    from .profile_scope import split_profile_retained

    return split_profile_retained(
        packages_to_remove,
        lockfile,
        lambda package: _removed_lock_key(package, lockfile),
    )


def _dry_run_with_selected_profile(
    packages_to_remove: list,
    retained_packages: list,
    modules_dir,
    logger: CommandLogger,
    apm_yml_path,
    *,
    surviving_dependencies: list,
    lockfile=None,
    still_needed: tuple[list, _StillNeededRepair] = ((), _NO_STILL_NEEDED_REPAIR),
) -> None:
    """Preview full, selected-profile-only and declaration-only removals."""
    if packages_to_remove:
        _dry_run_uninstall(
            packages_to_remove,
            modules_dir,
            logger,
            apm_yml_path,
            surviving_dependencies=surviving_dependencies,
            lockfile=lockfile,
        )
    _report_selected_profile_packages(retained_packages, logger, dry_run=True)
    _report_still_needed_packages(
        list(still_needed[0]), still_needed[1], lockfile, logger, dry_run=True
    )


def _retire_selected_profile_packages(
    lockfile,
    profile_keys: frozenset[str],
    profile_survivors: frozenset[str],
    retained_packages: list,
    logger: CommandLogger,
) -> bool:
    """Drop selected-profile rows after cleanup and report kept declarations."""
    if not profile_keys:
        return False
    from .profile_scope import retire_selected_profile_rows

    updated = retire_selected_profile_rows(lockfile, profile_keys, profile_survivors)
    _report_selected_profile_packages(retained_packages, logger, dry_run=False)
    return updated


def _plan_selected_profile_removal(
    lockfile,
    retained_packages: list,
    *,
    excluded_keys: set[str],
    modules_dir,
    apm_yml_path,
    logger: CommandLogger,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return keys losing only selected-profile rows, and rows kept on disk.

    Transitive dependencies reachable only from retained packages lose the
    same rows; their declarations and other rows stay.
    """
    if not retained_packages:
        return frozenset(), frozenset()
    from .profile_scope import selected_profile_survivors

    retained_orphans, _ = _project_transitive_orphans(
        lockfile,
        retained_packages,
        modules_dir,
        apm_yml_path,
        logger,
        warn_on_incomplete=False,
    )
    keys = {_removed_lock_key(package, lockfile) for package in retained_packages}
    keys = frozenset((keys | set(retained_orphans)) - excluded_keys)
    return keys, frozenset(selected_profile_survivors(lockfile, keys))


def _finish_selected_profile_uninstall(
    *,
    lockfile,
    lockfile_path,
    lock_updated: bool,
    retained_count: int,
    labels: tuple[str, ...],
    scope,
    manifest_path,
    logger: CommandLogger,
    verbose: bool,
    deploy_root,
) -> None:
    """Persist selected-profile row removal when every package stays declared."""
    if lock_updated:
        persisted = _persist_uninstall_lockfile(
            lockfile,
            lockfile_path,
            logger,
            IntegrationCleanupOutcome(counts={}, deployed_files={}, failed_paths=[], error_count=0),
            keep_empty=False,
        )
        if not persisted.saved:  # no success line after a failed lock save (#6966)
            logger.error("Uninstall incomplete: apm.lock.yaml was not updated (see above).")
            sys.exit(1)
        if not _retire_personal_after_commit(lockfile, lockfile_path, logger, persisted.before):
            sys.exit(1)
    _report_complete_once_committed(
        logger,
        f"Uninstall complete: removed {_count_noun(retained_count, 'package')} "
        "from the selected profile only",
    )
    _fire_uninstall_scripts(
        "post-uninstall",
        packages=labels,
        scope=scope,
        manifest_path=manifest_path,
        logger=logger,
        verbose=verbose,
        deploy_root=deploy_root,
    )


def _select_packages_or_exit(packages, current_deps, lockfile, *, logger, auth_resolver, dry_run):
    """Return the declared packages *packages* select; exit 1 before any change otherwise."""
    packages_to_remove, packages_not_found = _validate_uninstall_packages(
        packages, current_deps, logger, lockfile, auth_resolver=auth_resolver, dry_run=dry_run
    )
    if packages_not_found:
        logger.error(
            f"Uninstall aborted: {_count_noun(len(packages_not_found), 'requested package')} "
            "could not be selected. Resolve the errors above and retry; "
            "no changes were made."
        )
        sys.exit(1)
    if not packages_to_remove:
        logger.error("No packages were selected; no changes were made.")
        sys.exit(1)
    return packages_to_remove


def _replay_interrupted(scope, *, dry_run: bool, logger) -> None:
    """Replay what a killed install, update or uninstall left before apm.yml is read,
    as install and update do (G8 D, #6966): a rerun after a kill converges."""
    from ...install.errors import InstallFailureAlreadyRendered
    from ...install.transaction import replay_before_install_entry

    try:
        replay_before_install_entry(scope, dry_run=dry_run, logger=logger)
    except InstallFailureAlreadyRendered:
        sys.exit(1)


@click.command(
    help="Remove packages using manifest entries or direct locked keys from 'apm deps list'",
    short_help="Remove packages by manifest entry or locked key",
)
@click.argument("packages", nargs=-1, required=True)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview removal plan (pre-uninstall scripts still run)",
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed removal information")
@click.option(
    "--trust-lockfile",
    is_flag=True,
    help=(
        "When a file lacks deployment evidence (no receipt, source unreachable), "
        "delete it only if its bytes match apm.lock.yaml; keep every other file"
    ),
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Remove from the APM user home instead of the current project",
)
@click.pass_context
@serialized_lifecycle
@keeps_generated_marking
@lockfile_writer(LockfileWriter.UNINSTALL)
@drops_unbound_manifest
def uninstall(ctx, packages, dry_run, verbose, global_, trust_lockfile):
    """Remove APM packages from apm.yml and apm_modules (like npm uninstall).

    This command removes packages from both the apm.yml dependencies list
    and the apm_modules/ directory. It's the opposite of 'apm install <package>'.

    Examples:
        apm uninstall acme/my-package                # Remove one package
        apm uninstall org/pkg1 org/pkg2              # Remove multiple packages
        apm uninstall acme/my-package --dry-run      # Show what would be removed
        apm uninstall -g acme/my-package             # Remove from user scope
        apm uninstall my-plugin@official             # Remove by marketplace name
    """
    from ...core.scope import (
        InstallScope,
        get_apm_dir,
        get_deploy_root,
        get_manifest_path,
        get_modules_dir,
    )

    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    _enter_user_link_policy(ctx, global_)
    from ...core.remediation import bind_remedy_scope

    bind_remedy_scope(user_scope=global_)  # every remedy in this scope's form (#7365)
    from .._helpers import note_ignored_policy_variable

    note_ignored_policy_variable(user_scope=global_)

    manifest_path = get_manifest_path(scope)
    apm_dir = require_current_cli(get_apm_dir(scope), command="apm uninstall")
    deploy_root = get_deploy_root(scope)
    root_pin = root_identity(deploy_root)  # before any change: the trusted root (#4851)
    modules_dir = get_modules_dir(scope)
    from ...install.mcp.command import manifest_label

    manifest_display = (
        manifest_label(manifest_path) if scope is InstallScope.USER else APM_YML_FILENAME
    )

    logger = CommandLogger("uninstall", verbose=verbose, dry_run=dry_run)
    _replay_interrupted(scope, dry_run=dry_run, logger=logger)
    staged_local_refreshes = {}
    apm_package = None
    registration_token = _publish_native_registration(deploy_root, scope, manifest_path)
    host_scope = contextlib.ExitStack()
    try:
        # Check if apm.yml exists
        if not manifest_path.exists():
            if scope is InstallScope.USER:
                logger.error(
                    f"No user manifest found at {manifest_display}. Install a package globally "
                    "first with 'apm install -g <package>' or create the file manually."
                )
            else:
                logger.error(f"No {manifest_display} found. {PROJECT_MANIFEST_MISSING.sentence()}")
            sys.exit(1)

        if not packages:
            logger.error("No packages specified. Specify packages to uninstall.")
            sys.exit(1)

        if scope is InstallScope.USER:
            logger.progress(f"Uninstalling from user scope ({manifest_path.parent}/)")

        logger.start(f"Uninstalling {_count_noun(len(packages), 'package')}...")

        # Read current apm.yml
        from ...models.manifest_io import load_manifest_roundtrip

        apm_yml_path = manifest_path
        try:
            data = load_manifest_roundtrip(apm_yml_path) or {}
        except Exception as e:
            logger.error(f"Failed to read {manifest_display}: {e}")
            sys.exit(1)
        _enter_manifest_host_scope(host_scope, data, logger)

        # Track whether devDependencies was synthesised so we don't leave
        # an empty section behind for projects that never used --dev.
        had_dev_section, prod_deps, dev_deps, current_deps = _prepare_dependency_sections(data)
        # `apm install --dev <pkg>` writes under devDependencies.apm. Uninstall
        # must scan both sections so dev-installed packages are removable
        # (regression trap for #1549).

        # Load lockfile early: used for marketplace ref resolution in Step 1
        # and reused for MCP state capture and transitive orphan cleanup below.
        from ...deps.lockfile import LockFile, get_lockfile_path

        lockfile_path = get_lockfile_path(apm_dir)
        lockfile = LockFile.read(lockfile_path)

        # A local bundle is not in apm.yml; its hooks leave through the hook owner (#3700).
        if uninstall_selected_local_bundles(
            packages,
            current_deps,
            lockfile,
            scope=scope,
            manifest_path=manifest_path,
            logger=logger,
            dry_run=dry_run,
            preflight=_user_policy_preflight(scope, deploy_root, logger),
        ):
            return

        # Step 1: Validate packages
        from ...core.auth import AuthResolver

        # Lazy: only construct the resolver when we will actually call the registry.
        auth_resolver = None if dry_run else AuthResolver()
        packages_to_remove = _select_packages_or_exit(
            packages,
            current_deps,
            lockfile,
            logger=logger,
            auth_resolver=auth_resolver,
            dry_run=dry_run,
        )
        selected_package_labels = tuple(
            _dependency_lifecycle_label(package) for package in packages_to_remove
        )
        surviving_deps = list(current_deps)
        for declaration in manifest_declarations_of(current_deps, packages_to_remove):
            surviving_deps.remove(declaration)
        removed_keys = {_removed_lock_key(package, lockfile) for package in packages_to_remove}
        projected_orphans, _ = _project_transitive_orphans(
            lockfile,
            packages_to_remove,
            modules_dir,
            apm_yml_path,
            logger,
            warn_on_incomplete=False,
        )
        _preflight_uninstall_survivors(
            surviving_deps,
            modules_dir,
            lockfile=lockfile,
            excluded_keys=removed_keys | builtins.set(projected_orphans),
            source_root=manifest_path.parent,
        )
        if not dry_run:
            _refuse_unwritable_lockfile(lockfile, lockfile_path, removed_keys)
        # A still-needed local dependency refuses before scripts run (#4882);
        # the split repeats after them, since scripts may edit apm.yml.
        _split_removals(
            packages_to_remove,
            lockfile,
            (modules_dir, apm_yml_path),
            logger,
            user_scope=scope is InstallScope.USER,
            dry_run=dry_run,
            quiet=True,
        )

        # Fire scripts only after every requested identifier has selected one
        # dependency, so failed validation is an atomic no-op.
        _fire_uninstall_scripts(
            "pre-uninstall",
            packages=selected_package_labels,
            scope=scope,
            manifest_path=manifest_path,
            logger=logger,
            verbose=verbose,
            deploy_root=deploy_root,
        )

        # Pre-uninstall scripts may intentionally edit the manifest or lockfile.
        # Reload both, then revalidate without repeating success diagnostics so
        # those edits are preserved rather than overwritten by a stale snapshot.
        try:
            data = load_manifest_roundtrip(apm_yml_path) or {}
        except Exception as e:
            logger.error(f"Failed to re-read {manifest_display} after pre-uninstall: {e}")
            sys.exit(1)
        had_dev_section, prod_deps, dev_deps, current_deps = _prepare_dependency_sections(data)
        lockfile = LockFile.read(lockfile_path)
        native_before = _native_ownership_before(lockfile, lockfile_path)
        packages_to_remove, packages_not_found = _validate_uninstall_packages(
            packages,
            current_deps,
            logger,
            lockfile,
            auth_resolver=auth_resolver,
            dry_run=dry_run,
            log_matches=False,
        )
        if packages_not_found or not packages_to_remove:
            logger.error(
                "Uninstall aborted because pre-uninstall scripts changed dependency "
                "selection. Review apm.yml and retry; no APM writes were made."
            )
            sys.exit(1)
        selected_package_labels = tuple(
            _dependency_lifecycle_label(package) for package in packages_to_remove
        )
        (
            packages_to_remove,
            retained_packages,
            still_needed_packages,
            still_needed_repairs,
        ) = _split_removals(
            packages_to_remove,
            lockfile,
            (modules_dir, apm_yml_path),
            logger,
            user_scope=scope is InstallScope.USER,
            dry_run=dry_run,
        )
        surviving_deps = _surviving_declarations(
            current_deps, [*packages_to_remove, *still_needed_packages]
        )
        removed_keys = {_removed_lock_key(package, lockfile) for package in packages_to_remove}
        projected_orphans, _ = _project_transitive_orphans(
            lockfile,
            packages_to_remove,
            modules_dir,
            apm_yml_path,
            logger,
            warn_on_incomplete=False,
        )
        profile_keys, profile_survivors = _plan_selected_profile_removal(
            lockfile,
            retained_packages,
            excluded_keys=removed_keys | builtins.set(projected_orphans),
            modules_dir=modules_dir,
            apm_yml_path=apm_yml_path,
            logger=logger,
        )
        _preflight_uninstall_survivors(
            surviving_deps,
            modules_dir,
            lockfile=lockfile,
            excluded_keys=removed_keys | builtins.set(projected_orphans),
            source_root=manifest_path.parent,
        )
        survivor_trust = _preflight_uninstall_writes(
            surviving_deps,
            deploy_root,
            manifest_path,
            scope,
            logger,
            dry_run=dry_run,
            lockfile=lockfile,
            removed_keys=removed_keys | builtins.set(projected_orphans) | profile_keys,
            kept_paths=profile_survivors,
            packages=tuple(packages),
            trust_lockfile=trust_lockfile,
        )
        if not dry_run:
            staged_local_refreshes = _stage_shared_local_survivors(
                packages_to_remove,
                surviving_deps,
                modules_dir,
                manifest_path.parent,
                logger,
            )

        # Step 2: Dry run
        if dry_run:
            _dry_run_with_selected_profile(
                packages_to_remove,
                retained_packages,
                modules_dir,
                logger,
                apm_yml_path,
                surviving_dependencies=surviving_deps,
                lockfile=lockfile,
                still_needed=(still_needed_packages, still_needed_repairs),
            )
            return

        # Deletion evidence (#3701): receipts, or the locked render, which is
        # materialized here while the removed packages' sources still exist.
        deletion_evidence, consent_kept = _uninstall_evidence_preflight(
            lockfile,
            lockfile_path,
            deploy_root,
            removed_keys | builtins.set(projected_orphans) | profile_keys,
            profile_survivors,
            staged_local_refreshes,
            ([*packages_to_remove, *still_needed_packages], modules_dir, apm_yml_path),
            logger,
            user_scope=scope is InstallScope.USER,
            trust_lockfile=trust_lockfile,
            packages=tuple(packages),
        )

        # Remove package content before releasing declarations or ownership.
        # A failed recursive delete can be partial; retain metadata for retry,
        # rather than claiming that already-deleted files were rolled back.
        refreshed_survivor_keys = builtins.set()
        compile_inputs = _snapshot_compile_inputs(deploy_root, manifest_path, modules_dir, scope)
        _defer_hook_keeps(host_scope, lockfile, removed_keys, projected_orphans, scope, logger)
        try:
            from ...codex_plugins.registrar import remove_codex_plugins

            remove_codex_plugins(
                modules_dir=modules_dir,
                dependency_keys=removed_keys | builtins.set(projected_orphans),
                cwd=manifest_path.parent,
                scope=scope,
            )
            _remove_packages_from_disk(
                packages_to_remove,
                modules_dir,
                logger,
                staged_refreshes=staged_local_refreshes,
                refreshed_survivor_keys=refreshed_survivor_keys,
                lockfile=lockfile,
            )
            orphan_removed, actual_orphans = _cleanup_transitive_orphans(
                lockfile, packages_to_remove, modules_dir, apm_yml_path, logger
            )
            # Survivors whose selection shrinks are redeployed in full below.
            refreshed_survivor_keys |= _shrink_surviving_selections(
                lockfile,
                [*packages_to_remove, *still_needed_packages],
                modules_dir,
                apm_yml_path,
                logger,
            )
        except (OSError, PathTraversalError, LocalSurvivorRefreshError, CodexNativeError) as exc:
            _report_package_removal_failure(logger, exc, user_scope=scope is InstallScope.USER)
            sys.exit(1)

        # Step 3: Remove target-scoped files while their lockfile ownership is
        # still recoverable. The post-removal manifest can omit a removed
        # package's target, so its target must not be reconstructed from it.
        held_scripts: frozenset[str] = frozenset()
        if lockfile and (removed_keys or profile_keys):
            from ...install.manifest_reconcile import (
                SelectedCleanupOutcome,
                reconcile_target_deployed_files,
            )
            from ...integration.skill_layout import (
                recorded_deployed_paths,
                resolve_reintegration_targets,
            )

            cleanup_target_names = list(APMPackage.from_apm_yml(manifest_path).canonical_targets)
            cleanup_targets = resolve_reintegration_targets(
                deploy_root,
                user_scope=scope is InstallScope.USER,
                explicit_target=cleanup_target_names or None,
                recorded_paths=recorded_deployed_paths(lockfile),
            )
            cleanup_keys = removed_keys | builtins.set(projected_orphans) | profile_keys
            reconcile_target_deployed_files(
                project_root=deploy_root,
                lockfile=lockfile,
                active_targets=cleanup_targets,
                declared_targets=cleanup_targets,
                diagnostics=logger.diagnostics,
                evidence=deletion_evidence,
                dependency_keys=cleanup_keys,
                remove_selected_ownership=True,
                selected_outcome=(cleanup_outcome := SelectedCleanupOutcome()),
                user_scope=scope is InstallScope.USER,
                logger=logger,
                preserved_selected_values=profile_survivors  # + a user entry's script (R189c)
                | (
                    held_scripts := held_hook_scripts(
                        deploy_root,
                        cleanup_targets,
                        lockfile,
                        cleanup_keys,
                        logger,
                        user_scope=scope is InstallScope.USER,
                    )
                ),
            )
            _abort_if_retained_target_cleanup_paths(
                cleanup_outcome, lockfile, lockfile_path, logger, consent_kept, deletion_evidence
            )

        profile_lock_updated = _retire_selected_profile_packages(
            lockfile, profile_keys, profile_survivors, retained_packages, logger
        )
        if not packages_to_remove and not still_needed_packages:
            _finish_selected_profile_uninstall(
                lockfile=lockfile,
                lockfile_path=lockfile_path,
                lock_updated=profile_lock_updated,
                retained_count=len(retained_packages),
                labels=selected_package_labels,
                scope=scope,
                manifest_path=manifest_path,
                logger=logger,
                verbose=verbose,
                deploy_root=deploy_root,
            )
            return

        # Step 4: Remove from apm.yml, with each dropped package's own approval (#5694)
        printed: builtins.set[str] = builtins.set()
        dropped: list = []
        for section, declarations in (
            ("dependencies.apm", prod_deps),
            ("devDependencies.apm", dev_deps),
        ):
            for declaration in _manifest_declarations_to_drop(
                declarations, [*packages_to_remove, *still_needed_packages]
            ):
                declarations.remove(declaration)
                dropped.append(declaration)
                package_label = _dependency_public_label(declaration)
                _progress_once(
                    logger, printed, f"Removed {package_label} from {section} in apm.yml"
                )
        data["dependencies"]["apm"] = prod_deps
        data["devDependencies"]["apm"] = dev_deps
        survivors = [*prod_deps, *dev_deps]
        retire_dropped_approvals(data, dropped, packages_to_remove, survivors, logger, lockfile)
        # Drop empty devDependencies wrappers so the manifest stays clean
        # for projects that never used --dev.
        if not data["devDependencies"]["apm"]:
            del data["devDependencies"]["apm"]
            if not data["devDependencies"] and not had_dev_section:
                del data["devDependencies"]
        try:
            stage_manifest(
                apm_yml_path,
                data,
                modules_dir,
                user_scope=scope is InstallScope.USER,
                packages=packages,
            )
            logger.success(f"Updated {manifest_display}")
        except Exception as e:
            logger.error(f"Failed to write {manifest_display}: {e}")
            sys.exit(1)

        # Step 5: Capture pre-uninstall MCP state (lockfile already read above)
        _pre_uninstall_mcp_servers = (
            builtins.set(lockfile.mcp_servers) if lockfile else builtins.set()
        )

        # Step 8: Collect deployed files for removed packages (before lockfile mutation)
        # Orphans join the removed set; survivors whose hooks the gates no longer
        # allow are redeployed in full under install's gate (#4446).
        refreshed_survivor_keys, gate_excluded = gate_retired_hook_survivors(
            lockfile,
            modules_dir,
            manifest_path,
            deploy_root,
            _with_orphans(removed_keys, actual_orphans),
            refreshed_survivor_keys,
            user_scope=scope is InstallScope.USER,
            logger=logger,
        )
        all_deployed_files, all_deployed_file_hashes = _cleanup_state_unless_reanchor_refreshes(
            lockfile, removed_keys, refreshed_survivor_keys, still_needed_repairs, logger
        )
        # A kept hook entry's script also outlives the hook sync's sweep (R161a, R189c).
        all_deployed_files = all_deployed_files - held_scripts

        # Step 9: Mutate dependency state in memory. Persistence happens once
        # after survivor ownership, hashes, ledger, and MCP state agree.
        lockfile_updated = False
        # Rows removed here, so a file sync cannot remove keeps its claim (#4851).
        removed_rows = {}
        if lockfile:
            for pkg in packages_to_remove:
                key = _removed_lock_key(pkg, lockfile)
                if key in lockfile.dependencies:
                    removed_rows[key] = lockfile.dependencies.pop(key)
                    lockfile_updated = True
            lockfile_updated |= _pop_lock_rows(lockfile, actual_orphans, removed_rows)
            lockfile_updated |= _reparent_still_needed(lockfile, still_needed_repairs)

        # Step 10: Sync integrations
        cleaned = {
            "prompts": 0,
            "agents": 0,
            "skills": 0,
            "commands": 0,
            "hooks": 0,
            "instructions": 0,
        }
        surviving_deployed_files = {}
        integration_cleanup = IntegrationCleanupOutcome(
            counts=cleaned,
            deployed_files=surviving_deployed_files,
            failed_paths=[],
            error_count=0,
        )
        integration_cleanup, integration_cleanup_error = _sync_integrations_for_manifest(
            manifest_path=manifest_path,
            deploy_root=deploy_root,
            all_deployed_files=all_deployed_files,
            logger=logger,
            user_scope=scope is InstallScope.USER,
            lockfile=lockfile,
            modules_dir=modules_dir,
            deployed_file_hashes=all_deployed_file_hashes,
            default_counts=cleaned,
            excluded_survivor_keys=profile_keys | gate_excluded,
            evidence=deletion_evidence,
            executable_context=survivor_trust,
        )
        _report_consented_deletions(logger, deletion_evidence.take_consented_deletions())
        cleaned = integration_cleanup.counts
        surviving_deployed_files = integration_cleanup.deployed_files
        lockfile_ready = True

        if lockfile:
            try:
                from .lockfile_state import reconcile_uninstall_deployment_state

                lockfile_updated = (
                    reconcile_uninstall_deployment_state(
                        lockfile,
                        deploy_root=deploy_root,
                        all_deployed_files=all_deployed_files,
                        surviving_deployed_files=surviving_deployed_files,
                        fully_refreshed_dependency_keys=refreshed_survivor_keys,
                    )
                    or lockfile_updated
                )
            except Exception as state_err:
                lockfile_ready = False
                logger.warning(
                    "Lockfile state could not be reconciled. "
                    f"{LOCKFILE_STATE_UNRECONCILED.sentence()}"
                )
                logger.verbose_detail(f"Lockfile reconciliation error: {state_err}")

        for label, count in cleaned.items():
            if count > 0:
                kind = label.removesuffix("s")
                logger.progress(
                    f"Cleaned up {_count_noun(count, f'integrated {kind}')}", symbol="check"
                )
                logger.verbose_detail(f"    Removed {_count_noun(count, f'deployed {kind} file')}")

        # Step 11: MCP cleanup
        from ...adapters.client.intellij import IntelliJConfigError

        mcp_cleanup_error = None
        try:
            if _pre_uninstall_mcp_servers or (lockfile and lockfile.mcp_target_servers):
                apm_package = APMPackage.from_apm_yml(manifest_path)
                _cleanup_stale_mcp(
                    apm_package,
                    lockfile,
                    lockfile_path,
                    _pre_uninstall_mcp_servers,
                    modules_dir=get_modules_dir(scope),
                    project_root=deploy_root,
                    user_scope=scope is InstallScope.USER,
                    scope=scope,
                    persist=False,
                    logger=logger,
                )
        except (
            IntelliJConfigError,
            MCPUninstallCleanupError,
            PathTraversalError,
        ) as cleanup_error:
            # Only kept and released proven edits: the removal converged (QL ruling (1)).
            if not warn_released_only(cleanup_error, logger):
                mcp_cleanup_error = cleanup_error
                # The remedies render here, uninstall's own (remedy inventory).
                _report_mcp_cleanup_failure(
                    cleanup_error,
                    logger,
                    MCP_ENTRY_STALE.bind(fix="fix the MCP config path").sentence(),
                    MCP_ENTRY_STALE.bind(fix="fix the reported target configs").sentence(),
                )
        except Exception as cleanup_error:
            mcp_cleanup_error = cleanup_error
            logger.error(
                "Uninstall incomplete: package removal completed, but MCP cleanup failed: "
                f"{type(cleanup_error).__name__}: {cleanup_error}. "
                f"{MCP_ENTRY_STALE.bind(fix='fix the target config').sentence()} "
                "Lock ownership was retained."
            )
            logger.verbose_detail(traceback.format_exc().rstrip())

        lsp_lock_updated, lsp_cleanup_error = _cleanup_stale_lsp(
            apm_package=apm_package,
            manifest_path=manifest_path,
            lockfile=lockfile,
            lockfile_path=lockfile_path,
            modules_dir=modules_dir,
            deploy_root=deploy_root,
            user_scope=scope is InstallScope.USER,
            logger=logger,
        )
        lockfile_updated = lsp_lock_updated or lockfile_updated
        lockfile_ready = lockfile_ready and _retain_failed_claims(
            lockfile,
            removed_rows,
            (integration_cleanup, integration_cleanup_error),
            all_deployed_file_hashes,
            (deploy_root, manifest_path.parent, root_pin),
            logger,
        )

        # Persist survivors, then rebuild APM-owned native plugin registrations
        # from that locked state: only APM's own rows disappear, user bytes never do.
        lock_saved = _persist_lock_then_resync_native(
            lock_changed=bool(lockfile and (lockfile_updated or profile_lock_updated)),
            persist_allowed=bool(lockfile_ready and mcp_cleanup_error is None),
            lockfile=lockfile,
            lockfile_path=lockfile_path,
            logger=logger,
            integration_cleanup=integration_cleanup,
            deploy_root=deploy_root,
            modules_dir=modules_dir,
            scope=scope,
            native_before=native_before,
            still_needed_repairs=still_needed_repairs,
        )

        # Final summary: count each package once, whichever stores it left.
        summary = _still_needed_summary(
            (packages_to_remove, retained_packages, still_needed_packages),
            orphan_removed,
            still_needed_repairs,
            lockfile,
            logger,
        )
        if compile_inputs is not None:
            hint_compile_after_removal(compile_inputs, modules_dir, logger)
        cleanup_incomplete = _report_uninstall_outcome(
            logger,
            summary,
            integration_cleanup,
            integration_cleanup_error,
            mcp_cleanup_error,
            lsp_cleanup_error,
            deletion_evidence.take_consented_deletions(),
            lock_saved=lock_saved,
        )

        # Fire post-uninstall lifecycle scripts
        _fire_uninstall_scripts(
            "post-uninstall",
            packages=selected_package_labels,
            scope=scope,
            manifest_path=manifest_path,
            logger=logger,
            verbose=verbose,
            deploy_root=deploy_root,
        )
        if cleanup_incomplete:
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error uninstalling packages: {e}")
        sys.exit(1)
    finally:
        host_scope.close()
        _retire_native_registration(registration_token)
        _cleanup_staged_local_refreshes(staged_local_refreshes, modules_dir)


def _publish_native_registration(deploy_root, scope, manifest_path):
    """Publish the Copilot native-plugin capability for this uninstall.

    Reads the SAME canonical target declaration (the manifest's ``target:``/
    ``targets:`` field, via :func:`package_target_selection`) that ``install``
    and hook reconciliation already use -- never falls back to directory
    auto-detection, which would incorrectly treat ``copilot`` as active
    whenever a ``.github/`` directory happens to exist on disk regardless of
    what this project actually declares.
    """
    from ...copilot_plugins.capability import (
        activate_native_registration,
        resolve_native_registration_capability,
    )
    from ...core.scope import InstallScope
    from ...integration.targets import resolve_targets
    from ...models.apm_package import package_target_selection

    manifest_target = None
    with contextlib.suppress(Exception):
        manifest_target = package_target_selection(APMPackage.from_apm_yml(manifest_path))
    try:
        targets = resolve_targets(
            deploy_root, user_scope=scope is InstallScope.USER, explicit_target=manifest_target
        )
    except Exception:
        targets = ()
    return activate_native_registration(resolve_native_registration_capability(targets))


@dataclass(frozen=True)
class _NativeBefore:
    """Claude native ownership and lock bytes before uninstall mutates the lock."""

    ownership: dict
    lock_bytes: bytes | None

    def __bool__(self) -> bool:
        return bool(self.ownership)


def _native_ownership_before(lockfile, lockfile_path) -> _NativeBefore:
    """Snapshot what a failed native reconcile must restore (req-na-004)."""
    from ...claude_plugins.registrar import native_ownership
    from ...deps.lockfile_regular import read_lockfile_bytes

    if lockfile is None:
        return _NativeBefore({}, None)
    return _NativeBefore(native_ownership(lockfile), read_lockfile_bytes(lockfile_path))


def _resync_native_registration_after_uninstall(
    *, deploy_root, modules_dir, scope, lockfile, logger, native_before=None, lockfile_path=None
) -> None:
    """Retire removed native plugins from every harness through the shared owner."""
    from ...native_plugins.uninstall import reconcile_after_uninstall

    reconcile_after_uninstall(
        deploy_root=deploy_root,
        modules_dir=modules_dir,
        scope=scope,
        lockfile=lockfile,
        logger=logger,
        ownership=native_before.ownership if native_before is not None else None,
        lock_bytes=native_before.lock_bytes if native_before is not None else None,
        lockfile_path=lockfile_path,
    )


def _retire_native_registration(token) -> None:
    """Retire the published capability once the command finishes."""
    from ...copilot_plugins.capability import reset_native_registration

    if token is None:
        return
    # A token created in another context is not ours to reset.
    with contextlib.suppress(ValueError):
        reset_native_registration(token)


def _fire_uninstall_scripts(
    event_name: str,
    *,
    packages,
    scope,
    manifest_path,
    logger,
    verbose: bool,
    deploy_root,
) -> None:
    """Build a script runner and fire an uninstall lifecycle event.

    Best-effort: all exceptions are swallowed so scripts never block
    the uninstall flow.
    """
    import contextlib

    with contextlib.suppress(Exception):
        from apm_cli.core.lifecycle_scripts import (
            LifecycleEvent,
            PackageInfo,
            build_runner_from_context,
        )
        from apm_cli.core.scope import is_user_scope, manifest_root

        runner = build_runner_from_context(
            logger=logger,
            verbose=verbose,
            project_root=str(manifest_root(deploy_root, user_scope=is_user_scope(scope))),
        )

        pkg_infos = [PackageInfo(name=str(pkg)) for pkg in packages]
        scope_name = scope.value if hasattr(scope, "value") else str(scope)
        event = LifecycleEvent.create(
            event=event_name,
            packages=pkg_infos,
            scope=scope_name,
            working_directory=str(deploy_root),
        )

        runner.fire(event_name, event)
