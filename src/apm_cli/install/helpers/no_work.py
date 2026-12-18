"""Install-pipeline no-work and empty-lockfile handling."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.deps.lockfile_write_authority import lockfile_exists

if TYPE_CHECKING:
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext
    from apm_cli.models.apm_package import APMPackage


def write_empty_lockfile(
    apm_dir: Path,
    *,
    apm_package: APMPackage | None = None,
    logger: InstallLogger | None = None,
    lockfile_only: bool = True,
) -> None:
    """Persist dependency-free root intent without resolving sources or targets."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.context import InstallContext
    from apm_cli.install.phases.lockfile import LockfileBuilder

    lock_path = get_lockfile_path(apm_dir)
    existing_lock = LockFile.read(lock_path) if lockfile_exists(lock_path) else None
    builder = LockfileBuilder(
        InstallContext(
            project_root=apm_dir,
            apm_dir=apm_dir,
            apm_package=apm_package,
            existing_lockfile=existing_lock,
            logger=logger,
            lockfile_only=lockfile_only,
        )
    )
    builder.save_replacement_intent()


def _has_authored_rows(lockfile: LockFile | None) -> bool:
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    return lockfile is not None and bool(DeploymentLedgerCodec.authored_local_paths(lockfile))


def local_rows_need_reconciling(
    lockfile: LockFile | None,
    project_root: Path,
    package: object,
    *,
    target: str | list[str] | None,
    scope: object,
    target_decision: EffectiveTargetDecision | None = None,
    changes_only: bool = False,
) -> bool:
    """Return whether *lockfile*'s retained project rows give an install work.

    Rows outlive their deleted ``.apm/`` sources until stale cleanup runs;
    imperative bundle rows are not install-owned. *target* is the CLI
    selection the pipeline receives. When no target set resolves (no harness
    detected), the install stays a no-op instead of failing target resolution
    (#3179); several root harnesses resolve to their union (#5955 T3). Targets recalled from apm.lock.yaml
    itself (#5549) never authorize that cleanup: the no-op stays byte-identical.
    A receipted leftover waiting for cleanup is work too (#3188), and so is a
    merged hook entry no lock row accounts for (#6260).
    """
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.receipt_orphans import receipt_cleanup_pending
    from apm_cli.core.scope import is_user_scope
    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.install.overlay_pull_risk import personal_retirement_pending

    if (
        not is_user_scope(scope)
        and _lists_no_dependency(lockfile)
        and (
            receipt_cleanup_pending(
                project_root, lockfile, target=target, changes_only=changes_only
            )
            or personal_retirement_pending(project_root)
        )
    ):
        # A receipted file no lock entry claims after the last dependency left (#3188),
        # or a personal copy a denied cleanup kept (#6913); with any dependency row the
        # pipeline runs anyway and cleans up last.
        return True
    if (
        not is_user_scope(scope)
        and _lists_no_dependency(lockfile)
        and unlocked_hook_work(
            project_root, lockfile, getattr(target_decision, "canonical_targets", None)
        )
    ):
        # A merged entry no lock row accounts for after the last dependency left
        # (#6260); with any dependency row the pipeline runs anyway and retires it.
        return True
    if not _has_authored_rows(lockfile):
        return False
    if target_decision is not None:
        return _decides_targets(target_decision)
    try:
        decision = resolve_package_target_decision(
            project_root,
            package=package,
            explicit_target=target,
            user_scope=is_user_scope(scope),
            create_config=False,
        )
    except TargetResolutionError:
        return False
    return _decides_targets(decision)


def _lists_no_dependency(lockfile: LockFile | None) -> bool:
    from apm_cli.deps.lockfile import _SELF_KEY

    return lockfile is not None and all(key == _SELF_KEY for key in lockfile.dependencies)


def unlocked_hook_work(
    project_root: Path, lockfile: LockFile | None, target_names: Collection[str] | None = None
) -> bool:
    """Whether a merged hook entry here waits for retirement by a full install (#6260)."""
    from apm_cli.install import unlocked_hook_entries

    return unlocked_hook_entries.pending(project_root, lockfile, target_names)


def _decides_targets(decision: EffectiveTargetDecision) -> bool:
    """Whether *decision* names targets from intent, not from the lockfile's own record."""
    from apm_cli.core.target_detection import RECORDED_TARGETS_SOURCE

    return decision.value is not None and decision.source != RECORDED_TARGETS_SOURCE


def retained_local_work(
    ctx: InstallContext, lockfile: LockFile | None, lockfile_only: bool
) -> bool:
    """Pipeline view of :func:`local_rows_need_reconciling`, reusing the run's target decision.

    A receipted leftover is work too (#3188). ``apm lock`` never cleans up.
    """
    from apm_cli.core.receipt_orphans import receipt_cleanup_pending
    from apm_cli.core.scope import is_user_scope
    from apm_cli.install.deploy_replay_state import settled_interrupted_commit
    from apm_cli.install.overlay_pull_risk import personal_retirement_pending

    decision = ctx.target_decision
    return not lockfile_only and (
        settled_interrupted_commit()  # a killed run's after-commit steps are owed (#7007)
        or (decision is not None and decision.value is not None and _has_authored_rows(lockfile))
        # A receipted file no lock entry claims, e.g. after a pull dropped the last dependency.
        or receipt_cleanup_pending(
            ctx.project_root, lockfile, target=getattr(ctx, "target_override", None)
        )
        or (
            getattr(ctx, "project_root", None) is not None
            and not is_user_scope(getattr(ctx, "scope", None))
            and _lists_no_dependency(lockfile)
            and (
                unlocked_hook_work(
                    ctx.project_root, lockfile, getattr(decision, "canonical_targets", None)
                )
                # A personal copy a denied cleanup kept: the retry retires it (#6913).
                or personal_retirement_pending(ctx.project_root)
            )
        )
    )


def settle_dependency_free(project_root: Path, scope: object, package, logger) -> None:
    """apm.yml declares no APM dependency: release undeclared marketplaces (#5258) and
    name receipted leftovers no lockfile proves APM owns, never deleting them (#3188)."""
    from apm_cli.core.receipt_orphans import report_lockless_leftovers
    from apm_cli.core.scope import is_user_scope
    from apm_cli.native_plugins.claude_marketplaces import release_undeclared_marketplaces

    logger.verbose_detail("No APM dependencies found in apm.yml")
    release_undeclared_marketplaces(project_root, scope, logger)
    if not is_user_scope(scope):
        report_lockless_leftovers(project_root, package, logger)


def retire_after_settle(project_root: Path, scope: object, logger, *, held: bool) -> None:
    """A dependency-free install retires the personal files of packages its lock no
    longer installs (J34 S10), called once its service reconciliation settled, never in
    CI or when the run withholds its writes (*held*: --frozen; nothing personal
    changes there)."""
    from apm_cli.core.scope import is_user_scope
    from apm_cli.lens.ci_scope import is_ci

    if held or is_user_scope(scope) or is_ci():
        return
    from apm_cli.install.overlay_retire import retire_dead_at

    retire_dead_at(project_root, logger)  # one lstat when this clone has no overlay state


def is_no_work_install(
    *,
    all_apm_deps: Collection[object],
    root_has_local_primitives: bool,
    local_cleanup_pending: bool,
    has_orphan_deps: bool,
    lockfile_only: bool,
    apm_dir: Path | None,
    apm_package: APMPackage | None = None,
    logger: InstallLogger | None = None,
) -> bool:
    """Return whether an install has no deployment, cleanup, or lock work."""
    from apm_cli.install.deploy_replay_state import settled_interrupted_commit

    if all_apm_deps or root_has_local_primitives or local_cleanup_pending or has_orphan_deps:
        return False
    if settled_interrupted_commit():
        return False  # a killed run's commit settled: its after-commit steps are owed (#7007)
    if apm_dir is not None:
        write_empty_lockfile(
            apm_dir, apm_package=apm_package, logger=logger, lockfile_only=lockfile_only
        )
    return True
