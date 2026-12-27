"""APM prune command."""

import contextlib
import copy
import os
import sys
from pathlib import Path

import click

from apm_cli.core.remediation import (
    HOOK_CONFIG_STALE,
    PROJECT_MANIFEST_MISSING,
    PRUNE_INCOMPLETE,
    PRUNE_NATIVE_GATE_UNCHECKED,
    PRUNE_PARTIAL,
    PRUNE_PROMOTION_BLOCKED,
    PRUNE_REPLACED_PARENT,
)

from ..constants import APM_MODULES_DIR, APM_YML_FILENAME
from ..core.command_logger import CommandLogger
from ..core.deployment_ledger import DeploymentLedgerCodec
from ..core.deployment_state import LocatorKind
from ..core.receipt_orphans import receipt_orphans, remove_receipt_orphans
from ..core.scope import InstallScope, manifest_file

# APM Dependencies
from ..deps.lockfile import LockFile, LockfileFormatError, get_lockfile_path
from ..deps.lockfile_regular import read_lockfile_bytes
from ..deps.lockfile_write_authority import (
    LockfileWriter,
    discard_staged_lockfile_writes,
    flush_lockfile_writes,
    lockfile_writer,
    remove_lockfile,
)
from ..install.helpers.gitattributes import keeps_generated_marking
from ..install.locking import serialized_lifecycle_unless
from ..install.orphans import (
    InstalledPaths,
    OrphanOperation,
    ReachabilityProbe,
    decide_orphan_removal,
)
from ..install.overlay_pull_risk import cleanup_keeps, release_tracked_personal
from ..install.phases.finalize import hint_compile_after_removal, snapshot_compile_inputs
from ..install.transaction_journal import ApplyRestoreIncomplete, journaled_apply
from ..integration.base_integrator import BaseIntegrator
from ..integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from ..models.apm_package import APMPackage, package_target_selection
from ..models.dependency.materialization import MaterializationPathCollisionError
from ..native_plugins.uninstall import (
    NativeGateCheckError,
    preview_native_settings,
    retire_gated_native_plugins,
)
from ..utils.path_security import safe_rmtree
from ._helpers import _scan_installed_packages
from .uninstall.lockfile_state import lockfile_kept


def _orphan_decision(
    lockfile, apm_modules_dir: Path, declared_deps, project_root: Path, dev_refs=()
):
    """The orphan owner's prune decision for *lockfile* and what is installed now.

    *dev_refs* are the dev-only declarations; the walk visits them after
    production ones, so survivors take install's dev status (#5126).
    """
    installed = _scan_installed_packages(apm_modules_dir) if apm_modules_dir.exists() else set()
    return decide_orphan_removal(
        operation=OrphanOperation.PRUNE,
        roots=(),
        candidate_universe=lockfile,
        installed_paths=InstalledPaths(root=apm_modules_dir, packages=frozenset(installed)),
        resolved_keys=None,
        intended=declared_deps,
        materialized=None,
        reachability=ReachabilityProbe(
            project_root=project_root,
            apm_modules_dir=apm_modules_dir,
            direct_refs=tuple(
                ref
                for ref in declared_deps
                if ref.get_unique_key() not in {dev.get_unique_key() for dev in dev_refs}
            ),
            dev_refs=tuple(dev_refs),
        ),
        retired_roots=(),
        deployment_claims=None,
    )


def _retire_on_dropped_targets(hook_stats: dict, apm_package, project_root: Path, logger) -> dict:
    """Retire the pruned packages' proven entries on targets dropped from targets: (R149).

    An unproven entry left there is named once (R161a).
    """
    from ..core.invocation_memo import invocation_memo
    from ..integration._hook_dropped_targets import retire_removed_on_dropped_targets
    from ..integration.targets import resolve_targets

    explicit = list(apm_package.canonical_targets) or None
    targets = resolve_targets(project_root, user_scope=False, explicit_target=explicit)
    markers = frozenset(invocation_memo("hook_retiring_markers") or ())
    return retire_removed_on_dropped_targets(
        hook_stats, project_root, None, targets, user_scope=False, markers=markers, logger=logger
    )


def _kept_hook_files(hook_stats: dict, project_root: Path, hook_errors: int) -> str:
    """One kept line naming each hook config or sidecar prune could not reconcile (R133)."""
    from ..core.remediation import kept_file_message

    root = project_root.resolve().as_posix().rstrip("/") + "/"
    shown = sorted(
        {
            path[len(root) :] if path.startswith(root) else path
            for path in (Path(p).resolve().as_posix() for p in hook_stats.get("failed_paths", []))
        }
    )
    subject = ", ".join(shown) or f"hook entries of {hook_errors} pruned dependency(ies)"
    reason = "it could not be read or rewritten safely, so its hook entries stay"
    return kept_file_message(subject, reason, HOOK_CONFIG_STALE)


def _drop_pruned_rows(lockfile: LockFile, pruned_keys, project_root: Path) -> None:
    """Drop the pruned rows, noting their hook markers first (#5595).

    Hook reconciliation runs after the lock commit; a config shared with the
    other install scope still tells this scope's retired entries apart.
    """
    from ..integration.hook_shared_scope import note_retiring_dependencies

    note_retiring_dependencies(
        [lockfile.dependencies[key] for key in pruned_keys if key in lockfile.dependencies],
        project_root,
    )
    for dep_key in pruned_keys:
        lockfile.dependencies.pop(dep_key, None)


def pruned_hooks_preflight_refused(apm_package, project_root: Path, logger, decision=None) -> bool:
    """Refuse before any change when a merged hook config prune would rewrite is linked (#5587).

    Prune's hook reconciliation runs after the lock commit, so a link it must
    refuse would leave a partial prune; the refusal comes first instead. The
    caller runs it only when :func:`_prune_may_rewrite_hooks` says this prune can
    rewrite one (R132r); *decision* is the pre-pass decision.
    A config holding the pruned packages' entries that cannot be read (a
    directory, FIFO, malformed JSON, no permission) refuses too, through
    uninstall's owner (R171a, #5663): its scripts would go while its entries
    stayed.
    """
    from ..integration.hook_ownership import refused_hook_config_links
    from ..integration.hook_shared_scope import refuse_unreadable_shared_lockfile
    from ..integration.targets import active_targets, resolve_targets
    from ..utils.path_security import PathTraversalError, SymlinkedDeployError

    explicit = list(apm_package.canonical_targets) or None
    try:
        targets = resolve_targets(project_root, user_scope=False, explicit_target=explicit)
    except SymlinkedDeployError:
        # A linked primitive directory (.agents/skills, .claude/skills) is no
        # hook config; v0.39.2 pruned past it. Only each merged config's own
        # path, ancestors included, is judged below (#5674 review).
        try:
            targets = [
                scoped
                for target in active_targets(project_root, explicit, create_config=False)
                if (scoped := target.for_scope(user_scope=False)) is not None
            ]
        except Exception:
            return False
    except PathTraversalError as exc:
        if refuse_unreadable_shared_lockfile(project_root, logger, user_scope=False):
            return True  # an unknown selection checks every shared config (fail closed)
        # A target root escaping the project is the same refusal (#5587).
        logger.error(f"Prune stopped: {exc} Nothing was changed.")
        return True
    except Exception:
        # The reconciliation below reports an unresolvable target; fail closed meanwhile.
        return refuse_unreadable_shared_lockfile(project_root, logger, user_scope=False)
    names = {target.name for target in targets}
    # Only the configs prune reconciles: another target's shared file never blocks it (#5595).
    if refuse_unreadable_shared_lockfile(project_root, logger, user_scope=False, targets=names):
        return True
    # A link holding nothing APM recorded is left alone by cleanup too (#5653 review).
    from ..install.local_bundle_hook_trust import bundle_hook_recheck_targets

    # One target set (zp T1): the bundle re-check's own, dropped targets included.
    judged = bundle_hook_recheck_targets(targets, root=project_root, user_scope=False)
    owned = [target for target in judged if _holds_apm_hook_entries(project_root, target)]
    refused = refused_hook_config_links(project_root, owned)
    for shown in refused:
        logger.warning(f"Refusing to rewrite a linked hook config: {shown}")
    if refused:
        logger.error(
            "Prune stopped: project scope never writes through a linked hook config. "
            "Replace the link with a regular file or remove it, then retry; nothing was changed."
        )
        return True
    if decision is not None:
        pruned = frozenset(decision.removed_keys) | frozenset(decision.stale_keys)
        if pruned:
            _refuse_unreadable_pruned_hooks(project_root, targets, pruned, logger)
    return False


def _holds_apm_hook_entries(project_root: Path, target) -> bool:
    """Whether *target*'s merged hook config may hold an entry prune's cleanup rewrites.

    The cleanup's own rule (``sidecar_records_nothing``): a config whose
    ``apm-hooks.json`` records nothing, and whose readable bytes carry no inline
    ``_apm_source`` marker, is never touched, so a link there never blocks. A
    config that cannot be read (no permission, a dangling link) may hold APM's
    entries, so it counts as held: the refusal stays (fail closed).
    """
    from ..integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from ..integration.hook_ownership import sidecar_records_nothing
    from ..utils.path_security import open_regular_file

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:
        return False
    root = project_root / target.root_dir
    if not sidecar_records_nothing(root / _APM_HOOKS_SIDECAR):
        return True
    try:  # never blocks: a FIFO or other special file raises (#5561)
        with open_regular_file(root / config.config_filename, follow_links=True) as handle:
            return b'"_apm_source"' in handle.read()
    except OSError:
        return True  # unreadable: it may hold APM's entries (fail closed)


def _refuse_unreadable_pruned_hooks(project_root: Path, targets, pruned_keys, logger) -> None:
    """Exit 1, naming each config once, when one holding pruned entries cannot be read."""
    from ..core.remediation import PRUNE_HOOK_CONFIG_REFUSED
    from ..integration.hook_ownership import refused_uninstall_hook_configs
    from .uninstall.recorded_targets import stop_refused_uninstall

    unparseable: list[str] = []  # the parse owner's own line names that config once (#5609)
    unreadable = refused_uninstall_hook_configs(project_root, targets, unparseable)
    if unparseable or unreadable:  # uninstall's block: each config named once, one remedy
        stop_refused_uninstall(
            logger,
            [*unparseable, *(f"Preserved managed hook path: {shown}" for shown in unreadable)],
            PRUNE_HOOK_CONFIG_REFUSED.sentence(),
            command="Prune",
        )


def _refuse_lock_graph(lockfile: LockFile | None, removed: set[str], logger, note: str) -> None:
    """Exit 1 if the lock owner rejects *lockfile* without *removed* (#5140).

    Removing a replaced package's only parent leaves its row pointing at an
    absent parent. The check runs the owner's public graph rule on a shallow
    copy, without emitting YAML (#5185).
    """
    if lockfile is None or not removed:
        return
    remaining = copy.copy(lockfile)
    remaining.dependencies = {
        key: dep for key, dep in lockfile.dependencies.items() if key not in removed
    }
    try:
        remaining.validate_graph()
    except LockfileFormatError as exc:
        logger.error(f"Cannot prune {', '.join(sorted(removed))}: {exc}. {note}")
        logger.error_detail(PRUNE_REPLACED_PARENT.sentence())
        sys.exit(1)


def _decide_before_any_change(apm_package, apm_modules_dir: Path, logger):
    """Read-only pre-pass: decide, and refuse a broken lock graph, before prune changes anything.

    Returns ``(lockfile bytes, decision, lockfile)`` for the main pass to reuse
    while the lockfile is unchanged. Anything that stops the check refuses
    (fail closed).
    """
    project_root = Path.cwd()
    lockfile_path = get_lockfile_path(project_root)
    try:
        before = read_lockfile_bytes(lockfile_path) if lockfile_path.is_file() else None
        lockfile = LockFile.read(lockfile_path)
        declared = apm_package.get_all_apm_dependencies()
        decision = _orphan_decision(
            lockfile, apm_modules_dir, declared, project_root, _dev_only_refs(apm_package)
        )
    except (LockfileFormatError, MaterializationPathCollisionError) as exc:
        logger.error(str(exc))
        sys.exit(1)
    except Exception as exc:
        logger.error(f"Cannot prune: the dependency graph could not be checked ({exc}).")
        logger.error_detail("Nothing was changed.")
        sys.exit(1)
    removed = set(decision.removed_keys) | set(decision.stale_keys)
    _refuse_lock_graph(lockfile, removed, logger, "Nothing was changed.")
    _refuse_a_link_below_the_root(lockfile, removed, project_root, logger)
    return before, decision, lockfile


def _refuse_a_link_below_the_root(lockfile, removed: set[str], project_root: Path, logger) -> None:
    """R-5720-preflight (A2): a link below the project root on a path prune removes is
    refused before any change, named once."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.utils.path_security import link_below_root_refusal

    if lockfile is None or not removed:
        return
    paths = DeploymentLedgerCodec.cleanup_snapshot(lockfile, removed).paths
    relative = (p for p in paths if "://" not in p and not Path(p).is_absolute())
    if refusal := link_below_root_refusal(project_root, relative):
        logger.error(f"Prune stopped: {refusal} No APM writes were made.")
        sys.exit(1)


def _prune_may_rewrite_hooks(apm_package, decision, lockfile, ledger) -> bool:
    """Whether this prune can rewrite a merged hook config, so the link preflight applies.

    It can when it removes a package or a stale record, repairs a deployment
    owner, or re-checks a local bundle's deployed hooks. A prune with nothing
    to do writes no hook config, so a linked one never stops it (R132r).
    *ledger* is *lockfile*'s ledger, read once for the whole command; anything
    that cannot be checked counts as work (fail closed).
    """
    if decision.removed_keys or decision.stale_keys:
        return True
    bundle_paths: frozenset[str] = frozenset()
    if lockfile is not None:
        if ledger is None:
            return True
        if DeploymentLedgerCodec.owner_reference_violations(lockfile, ledger=ledger):
            return True
        # Only a bundle's deployed hooks are rechecked; a skill-only bundle rewrites none.
        bundle_paths = DeploymentLedgerCodec.local_bundle_values(ledger)
    from ..install.local_bundle_hook_trust import (
        bundle_hook_recheck_targets,
        deployed_bundle_hook_keys,
        read_bundle_hook_states,
        scope_bundle_hook_inputs,
    )

    try:
        root, targets, _allow = scope_bundle_hook_inputs(
            InstallScope.PROJECT, apm_package, no_policy=True, logger=None
        )
        targets = bundle_hook_recheck_targets(targets, root=root, user_scope=False)
        states = read_bundle_hook_states(root, targets)
        if deployed_bundle_hook_keys(root, targets, bundle_paths, states):
            return True
        return _unreadable_config_holds_a_bundle(root, states, fail_closed=bool(bundle_paths))
    except Exception:
        return True


def _unreadable_config_holds_a_bundle(root: Path, states, *, fail_closed: bool) -> bool:
    """Whether a merged config prune cannot read may still run a local bundle's hook (zp).

    A linked or unreadable config proves no approval, so deployed_bundle_hook_keys skips it;
    its sidecar still records the bundle entry, and a withdrawn approval must stop the
    prune at the link refusal; an inline-only bundle records no path, so the sidecar
    decides alone. An existing sidecar that cannot be read fails closed (*fail_closed*,
    when the lock records a local bundle).
    """
    from ..install.local_bundle_hook_states import _markers
    from ..integration.hook_integrator import _APM_HOOKS_SIDECAR
    from ..integration.hook_ownership import parse_local_bundle_hook_source

    for state in states.merged:
        if not state.config_unreadable:
            continue
        if state.sidecar_unreadable:
            if not fail_closed:
                continue
            sidecar = root / Path(state.label).parent / _APM_HOOKS_SIDECAR
            if os.path.lexists(sidecar):
                return True
            continue
        if any(parse_local_bundle_hook_source(m) for m in _markers(state.sidecar)):
            return True
    return False


def _refuse_linked_hooks_before_any_change(apm_package, early, logger, dry_run: bool):
    """Exit 1 when this prune would rewrite a linked hook config; return the early ledger.

    *early* is :func:`_decide_before_any_change`'s ``(bytes, decision, lockfile)``.
    """
    early_ledger = _read_ledger(early[2])
    # A dry run previews the same refusal through the same gate (RT F2): read-only.
    if _prune_may_rewrite_hooks(
        apm_package, early[1], early[2], early_ledger
    ) and pruned_hooks_preflight_refused(apm_package, Path.cwd(), logger, early[1]):
        sys.exit(1)
    return None if dry_run else early_ledger


def _read_ledger(lockfile):
    """*lockfile*'s deployment ledger, or ``None`` when absent or unreadable."""
    if lockfile is None:
        return None
    try:
        return DeploymentLedgerCodec.from_lockfile(lockfile)
    except Exception:
        return None


def _preflight_prune_survivors(
    apm_package: APMPackage,
    project_root: Path,
    apm_modules_dir: Path,
    *,
    lockfile: LockFile | None,
    excluded_keys: set[str],
) -> None:
    """Reject unsafe survivors before prune can mutate package or target state."""
    from ..agent_plugins.errors import preflight_reintegration_survivors
    from ..integration.hook_ownership import merged_hook_sources
    from ..models.apm_package import surviving_dependency_refs_for_reintegration

    survivors = surviving_dependency_refs_for_reintegration(
        apm_package,
        project_root,
        lockfile=lockfile,
    )
    preflight_reintegration_survivors(
        (
            dependency
            for dependency in survivors
            if dependency.get_unique_key() not in excluded_keys
        ),
        apm_modules_dir,
        hook_sources=merged_hook_sources(project_root, _harness_targets(project_root, apm_package)),
    )


@click.command(
    help=(
        "Remove APM packages absent from the resolved dependency graph "
        "and repair stale deployment owners"
    ),
    short_help="Remove packages absent from the dependency graph",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview package removal and ownership repair without mutating anything",
)
@click.pass_context
@serialized_lifecycle_unless("dry_run")
@keeps_generated_marking
@lockfile_writer(LockfileWriter.PRUNE)
def prune(ctx, dry_run):
    """Remove orphaned packages and repair stale deployment ownership.

    This command cleans up the apm_modules/ directory by removing packages that are
    neither declared in apm.yml nor retained as transitive nodes in apm.lock.yaml.
    It also reconciles invalid canonical deployment owners in the lockfile.

    Examples:
        apm prune           # Remove orphaned packages
        apm prune --dry-run # Show what would be removed
    """
    from ..deps.lockfile_generator import require_current_cli

    require_current_cli(Path.cwd(), command="apm prune")
    if not dry_run:
        from ..core.deployment_ledger import retire_receipts_of_missing_projects

        retire_receipts_of_missing_projects()
    apm_modules_dir = Path(APM_MODULES_DIR)
    logger = CommandLogger("prune", dry_run=dry_run)
    registration_token = _publish_native_registration(Path.cwd())
    try:
        if not manifest_file(Path(".")).exists():
            logger.error(f"No apm.yml found. {PROJECT_MANIFEST_MISSING.sentence()}")
            sys.exit(1)

        logger.start("Analyzing installed packages vs apm.yml...")

        try:
            apm_package = APMPackage.from_apm_yml(manifest_file(Path(".")))
        except Exception as e:
            logger.error(f"Failed to parse {APM_YML_FILENAME}: {e}")
            sys.exit(1)

        early = _decide_before_any_change(apm_package, apm_modules_dir, logger)
        # Before the first change, including the bundle-hook re-check below (#5587).
        # Read once: the main pass reuses it while the lockfile is unchanged.
        early_ledger = _refuse_linked_hooks_before_any_change(apm_package, early, logger, dry_run)

        if removed := set(early[1].removed_keys) | set(early[1].stale_keys):
            _preflight_prune_survivors(
                apm_package, Path.cwd(), apm_modules_dir, lockfile=early[2], excluded_keys=removed
            )

        # Runs before the lockfile is read: retiring a revoked bundle's hooks
        # rewrites apm.lock.yaml, and prune must not write a stale copy back.
        # A re-check that cannot resolve targets writes nothing; package
        # removal still proceeds, as with hook reconciliation below. Any other
        # re-check failure (policy, lockfile, integrator) fails closed.
        from ..core.remediation import BUNDLE_HOOKS_UNCHECKED
        from ..install.local_bundle_hook_trust import (
            BundleHookTargetsUnresolved,
            reconcile_scope_bundle_hooks,
        )

        try:
            reconcile_scope_bundle_hooks(
                InstallScope.PROJECT, apm_package, logger=logger, dry_run=dry_run
            )
            # Lockfile writes are staged: commit the re-check's rows now, or the main
            # pass compares stale disk bytes and writes the retired rows back (IT1).
            flush_lockfile_writes()
        except BundleHookTargetsUnresolved as e:
            logger.warning(
                f"Local bundle hooks were NOT re-checked: target resolution failed ({e}). "
                f"{BUNDLE_HOOKS_UNCHECKED.sentence()}"
            )
        except Exception as e:
            logger.error(f"Local bundle hook re-check failed: {e}")
            sys.exit(1)

        try:
            declared_deps = apm_package.get_all_apm_dependencies()
            project_root = Path.cwd()
            lockfile_path = get_lockfile_path(project_root)
            lockfile = LockFile.read(lockfile_path)
            native_before = _native_ownership(lockfile, lockfile_path)
            # A gate-retired native record makes this a lock-changing prune (#3921);
            # a dry run previews it without touching the lock (#4754).
            native_retired = retire_gated_native_plugins(
                lockfile,
                apm_modules_dir,
                manifest_file(project_root),
                project_root,
                logger,
                dry_run=dry_run,
            )
        except LockfileFormatError as e:
            logger.error(str(e))
            sys.exit(1)
        except NativeGateCheckError as e:
            logger.error(str(e))
            logger.error_detail(
                "Prune stopped before removing packages or native plugins. "
                f"{PRUNE_NATIVE_GATE_UNCHECKED.sentence()}"
            )
            sys.exit(1)
        except Exception as e:
            logger.error(f"Failed to parse {APM_YML_FILENAME}: {e}")
            sys.exit(1)

        try:
            # Reconciliation that left the lockfile as it was cannot change the decision.
            unchanged = not native_retired and early[0] == (
                read_lockfile_bytes(lockfile_path) if lockfile_path.is_file() else None
            )
            decision = (
                early[1]
                if unchanged
                else _orphan_decision(
                    lockfile,
                    apm_modules_dir,
                    declared_deps,
                    project_root,
                    _dev_only_refs(apm_package),
                )
            )
        except MaterializationPathCollisionError as e:
            logger.error(str(e))
            sys.exit(1)
        except Exception as e:
            logger.error(f"Failed to parse {APM_YML_FILENAME}: {e}")
            sys.exit(1)
        orphaned_packages = list(decision.removed_paths)
        orphaned_packages = _without_settled_copies(
            orphaned_packages, lockfile, decision, declared_deps, project_root
        )
        for package in decision.retained_paths:
            logger.progress(f"Retained {package}: required package content.")
        _warn_retained_rows(decision, lockfile, logger)
        missing_orphaned_keys = list(decision.stale_keys)
        deployment_ledger = (
            early_ledger
            if unchanged and early_ledger is not None
            else (DeploymentLedgerCodec.from_lockfile(lockfile) if lockfile is not None else None)
        )
        owner_violations = (
            DeploymentLedgerCodec.owner_reference_violations(
                lockfile,
                ledger=deployment_ledger,
            )
            if lockfile is not None
            else ()
        )

        # Staging records whose root is already gone must not keep authorizing
        # compile if the directory is recreated (#3705).
        absent_staging = (
            lockfile.absent_staging_slugs(apm_modules_dir) if lockfile is not None else []
        )

        # Receipted files no lock entry claims any more, e.g. after a pull
        # dropped their package (#3188); they go only if the prune succeeds.
        unclaimed_targets = _harness_targets(project_root, apm_package)
        unclaimed, prior_lockfile = _unclaimed_receipted_files(
            project_root, lockfile, unclaimed_targets
        )
        dry_run or release_tracked_personal(project_root, logger)  # a tracked path is git's
        if (
            not orphaned_packages
            and not missing_orphaned_keys
            and not owner_violations
            and not absent_staging
            and not native_retired
            and prior_lockfile is None
            and not _personal_retirement_pending(project_root, lockfile)
        ):
            logger.nothing_to_prune()
            _resync_native_plugins(
                project_root,
                apm_modules_dir,
                lockfile,
                logger,
                dry_run,
                native_before,
            )
            return

        planned_pruned_keys = set(decision.removed_keys)
        if orphaned_packages:
            logger.warning(f"Found {len(orphaned_packages)} orphaned package(s):")
            for pkg_name in orphaned_packages:
                suffix = " (would be removed)" if dry_run else ""
                logger.warning(f"  - {pkg_name}{suffix}")
        if owner_violations:
            logger.warning(
                f"Found {len(owner_violations)} invalid deployment ownership "
                "record(s) in apm.lock.yaml."
            )
        if missing_orphaned_keys:
            logger.progress(
                f"Found {len(missing_orphaned_keys)} stale lockfile dependency "
                "record(s) without removable package content."
            )
        if absent_staging:
            logger.progress(
                f"Found {len(absent_staging)} stale local bundle staging record(s) "
                f"without a staging directory: {', '.join(absent_staging)}."
            )

        if dry_run:
            if missing_orphaned_keys:
                logger.dry_run_notice(
                    f"remove {len(missing_orphaned_keys)} stale lockfile dependency record(s)"
                )
            if absent_staging:
                logger.dry_run_notice(
                    f"forget {len(absent_staging)} stale local bundle staging record(s)"
                )
            _preview_unclaimed(logger, unclaimed)
            _preview_dead_personal(
                project_root, lockfile, logger, planned_pruned_keys | set(missing_orphaned_keys)
            )
            planned_owner_repairs = (
                DeploymentLedgerCodec.owner_reference_violations(
                    lockfile,
                    excluded_dependency_keys=planned_pruned_keys,
                    ledger=deployment_ledger,
                )
                if lockfile is not None
                else ()
            )
            if planned_owner_repairs:
                logger.dry_run_notice(
                    f"repair {len(planned_owner_repairs)} deployment ownership record(s)"
                )
                for violation in planned_owner_repairs:
                    removed_owners = set(violation.invalid_owners)
                    if violation.invalid_active_owner is not None:
                        removed_owners.add(violation.invalid_active_owner)
                    locator = violation.locator
                    # Name the path and target; the composite ledger key is internal (#3994).
                    logger.dry_run_notice(
                        f"repair {locator.value} ({locator.target}): "
                        f"remove owner(s) {', '.join(sorted(removed_owners))}"
                    )
                    logger.verbose_detail(f"    ledger key: {locator.key}")
            preview_native_settings(
                lockfile,
                planned_pruned_keys | set(missing_orphaned_keys) | set(native_retired),
                apm_modules_dir,
                project_root,
                logger,
            )
            logger.success("Dry run complete - no changes made")
            return

        # Again on the lockfile reconciliation left, right before the first removal.
        rekey = _refuse_graph_then_plan_rekey(
            lockfile,
            planned_pruned_keys | set(missing_orphaned_keys),
            logger,
            (decision, declared_deps, project_root),
        )

        # Deletion evidence (#3701): receipts, or the locked render, which is
        # materialized now while the orphaned package sources still exist.
        deletion_evidence = DeploymentEvidence.collect(
            project_root,
            user_scope=False,
            lockfile=lockfile,
            lockfile_root=project_root,
            diagnostics=logger.diagnostics,
            # Not an integrating install: nothing was kept this run.
            kept=(),
        )
        if lockfile is not None:
            deletion_evidence.prepare(
                path
                for key in planned_pruned_keys
                if key in lockfile.dependencies
                for path in lockfile.dependencies[key].deployed_files
            )

        removed_count = 0
        failed_count = 0
        lsp_cleanup_error = None
        removed_packages: list[str] = []
        pruned_keys = list(missing_orphaned_keys)
        pruned_key_set = set(pruned_keys)
        deleted_pkg_paths: list[Path] = []
        failed_keys: set[str] = set()
        compile_inputs = snapshot_compile_inputs(
            project_root, package_target_selection(apm_package), apm_modules_dir
        )
        for org_repo_name in orphaned_packages:
            path_parts = org_repo_name.split("/")
            pkg_path = apm_modules_dir.joinpath(*path_parts)
            try:
                safe_rmtree(pkg_path, apm_modules_dir)
                logger.progress(f"Removed {org_repo_name}")
                removed_count += 1
                removed_packages.append(org_repo_name)
                for dep_key in decision.path_keys[org_repo_name]:
                    if dep_key not in pruned_key_set:
                        pruned_keys.append(dep_key)
                        pruned_key_set.add(dep_key)
                deleted_pkg_paths.append(pkg_path)
            except Exception as e:
                failed_count += 1
                failed_keys.update(decision.path_keys[org_repo_name])
                logger.error(f"Failed to remove {org_repo_name}: {e}")

        BaseIntegrator.cleanup_empty_parents(deleted_pkg_paths, stop_at=apm_modules_dir)
        pruned_keys = _keep_failed_chains(decision, lockfile, pruned_keys, failed_keys)

        # Deployed deletes are journaled until the lockfile commits: a failed commit
        # (an immutable apm.lock.yaml, a full disk) puts every deleted file back (#7250).
        with journaled_apply(project_root, until_lockfile_commits=True):
            if lockfile is not None:
                cleanup_claims = {
                    dep_key: (
                        tuple(lockfile.dependencies[dep_key].deployed_files),
                        dict(lockfile.dependencies[dep_key].deployed_file_hashes),
                    )
                    for dep_key in pruned_keys
                    if dep_key in lockfile.dependencies
                }
                reconciled = DeploymentLedgerCodec.reconcile_owner_references(
                    lockfile,
                    excluded_dependency_keys=pruned_keys,
                    ledger=deployment_ledger,
                    project_root=project_root,
                    diagnostics=logger.diagnostics,
                )
                retained_paths = {
                    DeploymentLedgerCodec.legacy_value(record.locator)
                    for record in reconciled.ledger.records.values()
                }
                deleted_targets: list[Path] = []
                trusted_cleanup_paths: set[str] = set()
                for dep_key, (paths, hashes) in cleanup_claims.items():
                    trusted_paths = set(paths)
                    trusted_cleanup_paths.update(trusted_paths)
                    owned = sorted(trusted_paths - retained_paths)
                    kept = cleanup_keeps(project_root, owned)  # never a tracked personal file (t5a)
                    cleanup = remove_stale_deployed_files(
                        {path for path in owned if path not in kept},
                        project_root,
                        dep_key=dep_key,
                        targets=None,
                        diagnostics=logger.diagnostics,
                        evidence=deletion_evidence,
                        recorded_hashes=hashes,
                        failed_path_retained=False,
                    )
                    logger.stale_cleanup(dep_key, cleanup)
                    deleted_targets.extend(cleanup.deleted_targets)

                BaseIntegrator.cleanup_empty_parents(
                    deleted_targets,
                    stop_at=project_root,
                )

                for violation in owner_violations:
                    locator = violation.locator
                    if (
                        locator.kind == LocatorKind.PROJECT_RELATIVE
                        and locator.value not in trusted_cleanup_paths
                        and (project_root / locator.value).exists()
                    ):
                        logger.diagnostics.warn(
                            f"Preserved {locator.value}: its deployment owner is "
                            "invalid, so the lockfile record was repaired without "
                            "deleting untrusted bytes. Inspect and remove the path "
                            "manually if it is no longer needed."
                        )

                _drop_pruned_rows(lockfile, pruned_keys, project_root)
                _reparent_survivors(lockfile, decision)
                lockfile.retire_local_staging([*removed_packages, *absent_staging])
                rekey = _apply_ledger_and_rekey(
                    reconciled.ledger, lockfile, rekey, apm_modules_dir, logger, removed_packages
                )
                _repoint_stale_declaring_parents(lockfile, project_root)
                _depths_from_recorded_parents(lockfile)
                lsp_cleanup_error = _cleanup_stale_server_configs(
                    apm_package,
                    lockfile,
                    lockfile_path,
                    apm_modules_dir,
                    project_root,
                    logger,
                    pruned_keys,
                )
                try:
                    if lockfile_kept(lockfile):
                        lockfile.write(lockfile_path)
                        flush_lockfile_writes()
                    else:
                        remove_lockfile(lockfile_path)
                except Exception as e:
                    _restore_rekeyed_dirs(rekey, apm_modules_dir, logger)
                    _exit_partial(logger, f"Failed to update apm.lock.yaml: {e}", removed_packages)

        receipt_cleaned = (
            0
            # A failed removal or LSP reconciliation fails the prune: delete nothing more.
            if failed_count or lsp_cleanup_error is not None or prior_lockfile is None
            else _remove_unclaimed(
                project_root, lockfile, prior_lockfile, logger, unclaimed_targets
            )
        )
        # Dead owners come from the receipt vs the current lock, never from pruned_keys:
        # after a pull the lock row is already gone (G9, J38).
        _retire_personal_outputs(
            project_root, lockfile, logger, skip=bool(dry_run or failed_count or lsp_cleanup_error)
        )

        _resync_native_plugins(
            project_root,
            apm_modules_dir,
            lockfile,
            logger,
            dry_run,
            native_before,
            rekey=rekey,
        )

        logger.render_summary()

        if pruned_keys:
            # Reconcile merged-hook ownership (settings.json / hooks.json
            # entries and their apm-hooks.json sidecars) for the packages
            # just pruned. This delegates to the same canonical
            # clear-then-rebuild owner `apm uninstall` already uses --
            # prune must not reimplement hook-entry filtering itself.
            # apm.yml is not mutated by prune (orphaned packages are, by
            # definition, already absent from it), so the manifest parsed
            # at the top of this command still reflects the desired state.
            #
            # Best-effort: package/lockfile pruning has already committed
            # by this point, so a reconciliation failure is a warning
            # (not an error) -- it does not roll back or fail the command.
            try:
                from ..integration.hook_integrator import HookIntegrator

                hook_stats = HookIntegrator().reconcile_after_removal(
                    apm_package, project_root, lockfile=lockfile
                )
                hook_stats = _retire_on_dropped_targets(
                    hook_stats, apm_package, project_root, logger
                )
                hook_errors = hook_stats.get("errors", 0)
                if hook_errors:
                    logger.warning(_kept_hook_files(hook_stats, project_root, hook_errors))
                elif hook_stats.get("merged_hooks_changed"):
                    logger.progress("Reconciled merged hook ownership for pruned package(s)")
            except Exception as e:
                logger.warning(
                    f"Hook reconciliation failed: {e}. Some hook entries may be "
                    f"stale -- {HOOK_CONFIG_STALE.clause()}."
                )

        hint_compile_after_removal(compile_inputs, apm_modules_dir, logger)

        if lsp_cleanup_error is not None:
            sys.exit(1)
        if failed_count:
            _exit_partial(
                logger,
                f"Prune incomplete: removed {removed_count} orphaned package(s); "
                f"failed to remove {failed_count} package(s).",
                [],
                PRUNE_INCOMPLETE,
            )

        _report_prune(
            logger, removed_count, pruned_keys, owner_violations, unclaimed, receipt_cleaned
        )

    except ApplyRestoreIncomplete as e:
        _exit_unrestored(logger, e)
    except Exception as e:
        logger.error(f"Error pruning packages: {e}")
        sys.exit(1)
    finally:
        _retire_native_registration(registration_token)


def _exit_unrestored(logger, error) -> None:
    """A failed prune could not put every deployed file back: name each one and where
    its pre-command copy is kept, never only the summary, then exit 1 (#7250)."""
    from ..install.deploy_replay_state import report_deploy_restore

    report_deploy_restore(logger, error.issues)
    sys.exit(1)


def _without_settled_copies(orphaned: list[str], lockfile, decision, declared_deps, project_root):
    """*orphaned* without the copies an interrupted re-anchor already moved into place
    (#7250). The re-key plan decides, by each survivor's planned destination; a plan
    that refuses changes nothing here, the planning before the first removal reports it."""
    if (
        lockfile is None
        or not orphaned
        or not getattr(decision, "rekeyed_keys", None)
        or getattr(decision, "reachability", None) is None
    ):
        return orphaned
    from .uninstall.local_reanchor import LocalReanchorRefused, plan_prune_rekey

    try:
        plan, _promoted = plan_prune_rekey(
            lockfile, decision, project_root, declared_deps, label=lambda key: key
        )
    except LocalReanchorRefused:
        return orphaned
    settled = {os.path.normcase(os.path.abspath(path)) for path in plan.settled}
    modules = Path(project_root) / APM_MODULES_DIR
    return [
        path
        for path in orphaned
        if os.path.normcase(os.path.abspath(modules.joinpath(*path.split("/")))) not in settled
    ]


def _refuse_graph_then_plan_rekey(lockfile, keys, logger, planning):
    """Refuse a broken lock graph, then plan the survivor re-key (#5435); before any removal."""
    from .uninstall.local_reanchor import plan_prune_rekey_or_exit

    _refuse_lock_graph(lockfile, keys, logger, "No package directory was removed.")
    decision, declared_deps, project_root = planning
    return plan_prune_rekey_or_exit(lockfile, decision, declared_deps, project_root, logger)


def _apply_ledger_and_rekey(
    ledger, lockfile, rekey, apm_modules_dir: Path, logger, removed_packages: list[str]
):
    """Apply the reconciled ledger, re-key survivors so the renamed owners stand, and move
    their apm_modules copies before the lock commits. Returns ``(plan, promoted, moved)``."""
    from types import SimpleNamespace

    from .uninstall.local_reanchor import _move_reanchored_dirs, apply_prune_rekey

    DeploymentLedgerCodec.apply_to_lockfile(ledger, lockfile)
    if rekey is None:
        return None
    apply_prune_rekey(lockfile, rekey)

    def move_failed(cause: str) -> None:
        # The moves were undone and the lock never written, but the orphan
        # directories are already gone: say so, never "every file is kept" (I7).
        logger.render_summary()
        _exit_partial(
            logger,
            f"The re-keyed package's apm_modules directory could not be moved {cause}; "
            "apm.lock.yaml was not changed.",
            removed_packages,
        )

    moved = _move_reanchored_dirs(
        SimpleNamespace(reanchor=rekey[0]), apm_modules_dir, logger, on_failure=move_failed
    )
    return (*rekey, moved)


def _exit_partial(logger, failure: str, removed_packages: list[str], remedy=PRUNE_PARTIAL) -> None:
    """Report a prune that failed after removing directories, then exit 1.

    What already went and the catalog *remedy* (PRUNE_PARTIAL, or PRUNE_INCOMPLETE
    for a failed removal) follow the ``[x]`` line on its stream (stderr), so the
    failure's next step comes right after it, never a stdout line printed before it.
    """
    from ..utils.console import _rich_echo

    logger.error(failure)
    if removed_packages:
        _rich_echo(f"Package directories already removed: {', '.join(removed_packages)}.", err=True)
    _rich_echo(f"Filesystem cleanup may be partial. {remedy.sentence()}", err=True)
    sys.exit(1)


def _restore_rekeyed_dirs(rekey, apm_modules_dir: Path, logger) -> None:
    """The lock did not commit: move re-keyed copies back, then render the summary.

    The staged lock is discarded first, so the writer scope never retries it after
    the deployed files were restored (#7250)."""
    discard_staged_lockfile_writes()
    if rekey is not None and len(rekey) == 3:
        from .uninstall.local_reanchor import _report_unrestored, _restore_reanchored_dirs

        _report_unrestored(_restore_reanchored_dirs(rekey[2], apm_modules_dir), logger)
    logger.render_summary()


def _personal_retirement_pending(project_root: Path, lockfile) -> bool:
    """Whether a pulled lock dropped a package whose personal files this clone still
    holds: prune (and its dry run) has that work even with no orphan left (G9)."""
    from ..install.overlay_retire import retirement_pending

    return retirement_pending(project_root, lockfile)


def _preview_dead_personal(project_root: Path, lockfile, logger, removed=()) -> None:
    """The dry run names each personal file of a dropped package it would retire or keep."""
    from ..install.overlay_retire import preview_dead_personal
    from ..install.overlay_state_file import OverlayStateUnreadable

    with contextlib.suppress(OverlayStateUnreadable):  # the real run names an unreadable one
        for line in preview_dead_personal(project_root, lockfile, removed):
            logger.dry_run_notice(line)


def _retire_personal_outputs(project_root: Path, lockfile, logger, *, skip: bool = False) -> None:
    """A pruned package's personal-harness files go too, as uninstall's (#5955 S4)."""
    from ..install.overlay_retire import retire_uninstalled
    from ..install.overlay_state_file import OverlayStateUnreadable, name_unreadable
    from ..install.post_commit_state import unfailing_state_write

    if skip:  # a dry run, or a failed removal: nothing personal changes either
        return
    try:
        notes = unfailing_state_write(
            project_root,
            lambda: retire_uninstalled(
                project_root, lockfile, named=logger.progress, noted=logger.warning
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


def _harness_targets(project_root: Path, apm_package) -> list:
    """The harnesses apm.yml deploys; none (keep every file) when they cannot be resolved."""
    from ..integration.targets import resolve_targets

    explicit = list(apm_package.canonical_targets) or None
    try:
        return resolve_targets(project_root, user_scope=False, explicit_target=explicit)
    except Exception:
        return []


def _unclaimed_receipted_files(project_root: Path, lockfile: LockFile | None, targets):
    """Receipted files no lock entry claims (#3188), and the lock they were judged against.

    The lock is ``None`` when there is no receipt work: neither a file to remove
    nor a stale receipt (its file already gone) to retire.
    """
    missing: list[Path] = []
    unclaimed = receipt_orphans(
        project_root,
        InstallScope.PROJECT,
        lockfile,
        targets=targets,
        missing=missing,
        retires_personal=False,
    )
    return unclaimed, copy.deepcopy(lockfile) if unclaimed or missing else None


def _preview_unclaimed(logger, unclaimed) -> None:
    for orphan in unclaimed:
        verb = "remove" if orphan.held else "keep edited"
        logger.dry_run_notice(f"{verb} {orphan.path}: no package in apm.lock.yaml claims it")


def _remove_unclaimed(project_root: Path, lockfile, prior, logger, targets) -> int:
    """Delete the receipted files a successful prune leaves unclaimed; return how many."""
    return logger.receipt_orphan_cleanup(
        remove_receipt_orphans(
            project_root,
            InstallScope.PROJECT,
            lockfile,
            diagnostics=logger.diagnostics,
            targets=targets,
            prior=prior,
            retires_personal=False,
        )
    )


def _report_prune(
    logger, removed_count: int, pruned_keys, owner_violations, unclaimed, receipt_cleaned: int
) -> None:
    """The one summary line of a prune that ran to completion."""
    if removed_count > 0:
        message = f"Pruned {removed_count} orphaned package(s)"
        if owner_violations:
            message += f" and repaired {len(owner_violations)} deployment ownership record(s)"
        logger.success(message)
    elif pruned_keys:
        logger.success(f"Repaired {len(pruned_keys)} stale dependency record(s)")
    elif owner_violations:
        logger.success(f"Repaired {len(owner_violations)} deployment ownership record(s)")
    elif unclaimed and receipt_cleaned:
        logger.success(f"Cleaned {receipt_cleaned} deployed file(s) no package claims")
    elif unclaimed:
        logger.warning("No files were removed")
    else:
        logger.warning("No packages were removed")


def _keep_failed_chains(
    decision, lockfile, pruned_keys: list[str], failed_keys: set[str]
) -> list[str]:
    """The pruned keys minus the parent chain of every row whose removal failed (#5238).

    A failed row keeps its pruned parents' lock rows, so the retry can still
    read the graph and finish instead of retaining the row forever.
    """
    if not failed_keys or lockfile is None:
        return pruned_keys
    pinned = decision.failed_removal_chains(lockfile, pruned_keys, failed_keys)
    return [key for key in pruned_keys if key not in pinned]


def _cleanup_stale_server_configs(
    apm_package, lockfile, lockfile_path, apm_modules_dir, project_root, logger, pruned_keys
):
    """Retire pruned packages' MCP and LSP servers through uninstall's owners.

    Returns the LSP cleanup error, already reported, or None (#5250).
    """
    if not pruned_keys:
        return None
    if lockfile.mcp_servers or lockfile.mcp_target_servers:
        from .uninstall.engine import _cleanup_stale_mcp
        from .uninstall.engine_support import MCPUninstallCleanupError, warn_released_only

        try:
            _cleanup_stale_mcp(
                apm_package,
                lockfile,
                lockfile_path,
                set(lockfile.mcp_servers),
                modules_dir=apm_modules_dir,
                project_root=project_root,
                scope=InstallScope.PROJECT,
                persist=False,
            )
        except MCPUninstallCleanupError as exc:
            # Only kept and released proven edits: prune converged (QL ruling (1)).
            if not warn_released_only(exc, logger):
                raise
    # Only lock-owned entries of packages no survivor declares go.
    from .uninstall.cli import _cleanup_stale_lsp

    _, error = _cleanup_stale_lsp(
        apm_package=apm_package,
        manifest_path=manifest_file(project_root),
        lockfile=lockfile,
        lockfile_path=lockfile_path,
        modules_dir=apm_modules_dir,
        deploy_root=project_root,
        user_scope=False,
        logger=logger,
        command="Prune",
    )
    return error


def _warn_retained_rows(decision, lockfile, logger) -> None:
    """Name every row prune keeps because it cannot prove removal safe (#4989)."""

    def name(dep_key: str) -> str:
        locked = lockfile.dependencies.get(dep_key) if lockfile is not None else None
        return locked.repo_url if locked is not None else dep_key

    for dep_key, reason in decision.anchored_keys.items():
        logger.warning(f"Retained {name(dep_key)}: {reason}.")
    for dep_key, reason in decision.unverified_keys.items():
        logger.warning(
            f"Retained {name(dep_key)}: the dependency graph could not be read completely, "
            f"so prune cannot prove no package still needs it ({reason}). Restore the "
            "unreadable package, then prune again."
        )
    for declared in decision.blocked_promotions:
        logger.warning(
            f"Left {declared} recorded under its parent in apm.lock.yaml: apm.yml now "
            f"declares it, but prune did not promote it. {PRUNE_PROMOTION_BLOCKED.sentence()}"
        )


def _dev_only_refs(apm_package):
    """Dev declarations not also declared for production: install's is_dev roots."""
    production = {ref.get_unique_key() for ref in apm_package.get_apm_dependencies()}
    return [
        ref
        for ref in apm_package.get_dev_apm_dependencies()
        if ref.get_unique_key() not in production
    ]


def _reparent_survivors(lockfile, decision) -> None:
    """Record each survivor's parent, depth and dev status as install records them.

    A survivor whose parent was pruned takes the parent install records
    (#4989); every walked survivor takes the depth and dev status (#5126).
    """
    if decision.reachability is None:
        return
    for key, is_dev in decision.rescued_dev.items():
        if key in lockfile.dependencies:
            lockfile.dependencies[key].is_dev = is_dev
    for key, depth in decision.rescued_depths.items():
        if key in lockfile.dependencies:
            lockfile.dependencies[key].depth = depth
    if not decision.rescued_parents:
        return
    from .uninstall.local_reanchor import LocalReanchorPlan, apply_local_reanchor, reparent_rows

    declaring, resolved = reparent_rows(
        lockfile, decision.reachability, decision.rescued_parents, locked_identity=True
    )
    apply_local_reanchor(
        lockfile, LocalReanchorPlan(declaring_parents=declaring, resolved_by=resolved)
    )
    for key, parent in resolved.items():
        if key in lockfile.dependencies and parent is not None:
            lockfile.dependencies[key].resolved_by = parent


def _repoint_stale_declaring_parents(lockfile, project_root: Path) -> None:
    """A local row whose ``declaring_parent`` names a row prune removed records the
    parent its ``resolved_by`` names, as install records it (#7048, req-mf-016 (h)):
    the field is dropped when only the root manifest declares the row now.

    Without it the written lock names a parent no row holds, so its anchor cannot be
    recomputed. A ``resolved_by`` several local rows share (ambiguous) is left alone.
    """
    from ..deps.path_anchoring import build_local_parent_index, locked_parents

    index = build_local_parent_index(lockfile)
    for row in list(lockfile.dependencies.values()):
        key = row.declaring_parent
        if not key or lockfile.get_dependency(key) is not None:
            continue
        parents = locked_parents(lockfile, row, parent_index=index) if row.resolved_by else (None,)
        if len(parents) == 1:
            _record_declarer(lockfile, row, parents[0], project_root)


def _record_declarer(lockfile, row, parent, project_root: Path) -> None:
    """Record *parent* (None: the root manifest) as *row*'s declarer and spell its
    ``local_path`` from that parent's directory, so ``anchored_local_path`` (and the
    row's key) stays the directory the recorded parent and path recompute to."""
    from ..deps.path_anchoring import LocalResolutionError, resolve_local_dep_dir, spell_local_path

    root = project_root.resolve()
    try:
        base = root if parent is None else resolve_local_dep_dir(parent, lockfile, root)
    except LocalResolutionError:
        return  # an unresolvable parent chain keeps the row as recorded
    row.declaring_parent = None if parent is None else parent.get_unique_key()
    if row.anchored_local_path and row.local_path and row.replacement is None:
        row.local_path = spell_local_path(base, row.local_path, root / row.anchored_local_path)


def _recorded_parent(row, declaring: dict, resolving: dict):
    """The lock row *row* records as its parent, or None (direct, unknown or ambiguous)."""
    key = row.declaring_parent
    parent = declaring.get(key) if key is not None else None
    if parent is None and row.resolved_by is not None:
        parent = resolving.get(row.resolved_by)
    return parent


def _depths_from_recorded_parents(lockfile) -> None:
    """Each row prune writes sits one below the parent it records (#6421).

    A row's depth becomes its recorded parent's depth plus one (a direct row
    counts as 1), cascading top-down. The recorded parent is never changed;
    which parent wins stays install's (#5435). A row whose depth already agrees
    is left untouched, and so is one whose recorded parent identity several
    rows share (ambiguous), or that closes a cycle. The walk is iterative and
    memoized: one parent lookup per row, no recursion limit (#6484).
    """
    from ..deps.lockfile import lockfile_parent_identity
    from ..deps.reachability import parent_identity_counts
    from .uninstall.local_reanchor import _declaring_identity

    rows = list(lockfile.dependencies.values())
    declaring = {_declaring_identity(row): row for row in rows}
    shared = parent_identity_counts(lockfile)
    resolving = {
        identity: row
        for row in rows
        if shared[identity := lockfile_parent_identity(row, lockfile.replacements)] == 1
    }
    settled: dict[int, int] = {}
    for start in rows:
        # Climb to a settled row or a chain top, then settle the climbed rows top-down.
        trail: list = []
        on_trail: set[int] = set()
        row = start
        while id(row) not in settled:
            parent = _recorded_parent(row, declaring, resolving)
            if parent is None or parent is row or id(parent) in on_trail:
                settled[id(row)] = row.depth or 1
                break
            trail.append(row)
            on_trail.add(id(row))
            row = parent
        depth = settled[id(row)]
        for row in reversed(trail):
            depth += 1
            if row.depth != depth:
                row.depth = depth
            settled[id(row)] = depth


def _native_ownership(lockfile, lockfile_path):
    """Native ownership and lock bytes before prune mutates the lock (req-na-004)."""
    from ..claude_plugins.registrar import native_ownership

    if lockfile is None:
        return None, None
    return native_ownership(lockfile), read_lockfile_bytes(lockfile_path)


def _resync_native_plugins(
    project_root, apm_modules_dir, lockfile, logger, dry_run: bool, native_before, rekey=None
) -> None:
    """Retire pruned and gate-retired native plugins through the shared owner.

    A committed survivor re-key (#5435) first carries its receipts.
    """
    from ..claude_plugins.admission import ClaudeNativePluginError
    from ..native_plugins.uninstall import reconcile_after_uninstall

    if rekey is not None and len(rekey) == 3:
        from .uninstall.local_reanchor import commit_prune_rekey_receipts

        commit_prune_rekey_receipts(
            rekey[:2], get_lockfile_path(project_root), project_root, rekey[2], logger
        )

    ownership, lock_bytes = native_before
    try:
        reconcile_after_uninstall(
            deploy_root=project_root,
            modules_dir=apm_modules_dir.absolute(),
            scope=InstallScope.PROJECT,
            lockfile=lockfile,
            logger=logger,
            ownership=ownership,
            lock_bytes=lock_bytes,
            lockfile_path=get_lockfile_path(project_root),
            dry_run=dry_run,
        )
    except ClaudeNativePluginError as exc:
        logger.error(str(exc))
        sys.exit(1)


def _publish_native_registration(project_root: Path):
    """Publish the Copilot native-plugin capability for this prune.

    Reads the SAME canonical target declaration (``apm.yml``'s ``target:``/
    ``targets:`` field, via :func:`package_target_selection`) that ``install``
    and hook reconciliation already use -- never falls back to directory
    auto-detection, which would incorrectly treat ``copilot`` as active
    whenever a ``.github/`` directory happens to exist on disk regardless of
    what this project actually declares.
    """
    from ..copilot_plugins.capability import (
        activate_native_registration,
        resolve_native_registration_capability,
    )
    from ..integration.targets import resolve_targets
    from ..models.apm_package import package_target_selection

    manifest_target = None
    with contextlib.suppress(Exception):
        manifest_target = package_target_selection(
            APMPackage.from_apm_yml(manifest_file(project_root))
        )
    try:
        targets = resolve_targets(project_root, user_scope=False, explicit_target=manifest_target)
    except Exception:
        targets = ()
    return activate_native_registration(resolve_native_registration_capability(targets))


def _retire_native_registration(token) -> None:
    """Retire the published capability once the command finishes."""
    from ..copilot_plugins.capability import reset_native_registration

    if token is None:
        return
    # A token created in another context is not ours to reset.
    with contextlib.suppress(ValueError):
        reset_native_registration(token)
