"""Dry-run presentation for ``apm install --dry-run``.

Extracted from ``commands/install.py`` (P2.S5) -- faithful copy of the
original block that lived at lines 525-581.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from apm_cli.core.remediation import DRY_RUN_INCOMPLETE, kept_note
from apm_cli.install.dry_run_plan import ProspectiveInstallPlan

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.deps.lockfile import LockFile


def render_and_exit(
    *,
    logger: InstallLogger,
    plan: ProspectiveInstallPlan,
    update: bool,
    apm_dir: Path,
    local_cleanup_pending: Callable[[LockFile], bool] | None = None,
    project_root: Path | None = None,
    no_policy: bool = False,
    scope: object = None,
) -> None:
    """Render the dry-run preview to the user.

    The caller is responsible for ``return``-ing after this function
    completes -- this function does NOT exit or return early on its own.
    """
    from apm_cli.deps.lockfile import LockFile, LockfileConflictError, get_lockfile_path

    logger.progress("Dry run mode - showing what would change:")

    selected_apm_dependencies = plan.selected_apm_dependencies if plan.should_install_apm else ()

    if selected_apm_dependencies:
        logger.progress(f"APM dependencies ({len(selected_apm_dependencies)}):")
        for dep in selected_apm_dependencies:
            action = (
                "skip"
                if plan.skips(dep) is not None
                else "update"
                if update or dep.get_identity() in plan.updated_apm_identities
                else "install"
            )
            logger.progress(f"  - {dep.to_display_reference()} -> {action}")
        # The diagnostic a real install records for each skipped package (#5781).
        for dep in selected_apm_dependencies:
            if (skip := plan.skips(dep)) is not None:
                package_key, message = skip
                logger.warning(f"  [!] [{package_key}] {message}", symbol=None)

    _render_mcp_dependencies(logger, plan, project_root, no_policy=no_policy)

    if plan.selected_lsp_dependencies:
        logger.progress(f"LSP servers to configure ({plan.lsp_dependency_count}):")
        for dep in plan.selected_lsp_dependencies:
            logger.progress(f"  - {dep}")

    if (
        not selected_apm_dependencies
        and not plan.selected_mcp_dependencies
        and not plan.selected_lsp_dependencies
    ):
        if (
            plan.should_install_apm
            and not plan.should_install_mcp
            and (plan.mcp_dependencies or plan.lsp_dependencies)
        ):
            logger.progress(
                "No APM dependencies selected by --only=apm. "
                "Drop --only to preview MCP/LSP dependencies."
            )
        elif not plan.should_install_apm and plan.all_apm_dependencies:
            logger.progress(
                "No MCP/LSP dependencies selected by --only=mcp. "
                "Drop --only to preview APM dependencies."
            )
        else:
            logger.progress("No dependencies found in apm.yml")

    for error in plan.dependency_declaration_errors:
        # Shown without --verbose: install refuses these whatever is cached.
        logger.warning(f"apm install would refuse: {error}")
    if plan.dependency_preview_errors:
        logger.dry_run_notice(
            "Dependency preview incomplete; showing only locally known dependencies. "
            f"Orphan removals are not previewed. {DRY_RUN_INCOMPLETE.sentence()}"
        )
        for error in plan.dependency_preview_errors:
            if error not in plan.dependency_declaration_errors:
                logger.verbose_detail(error)

    try:
        _dryrun_lock = LockFile.read(get_lockfile_path(apm_dir))
    except LockfileConflictError as exc:
        logger.warning(str(exc))
        _dryrun_lock = None
    except Exception:
        _dryrun_lock = None
    if _dryrun_lock and plan.should_install_apm and not plan.dependency_preview_errors:
        _orphan_preview = _preview_orphan_files(_dryrun_lock, plan, logger, project_root)
        _predicted_keeps = _kept_orphans(_dryrun_lock, _orphan_preview, apm_dir, project_root)
        _orphan_preview -= set(_predicted_keeps)
        if _orphan_preview:
            logger.progress(
                f"Files that would be removed (packages no longer in apm.yml): "
                f"{len(_orphan_preview)}"
            )
            for _orphan in sorted(_orphan_preview)[:10]:
                logger.progress(f"  - {_orphan}")
            if len(_orphan_preview) > 10:
                logger.progress(f"  ... and {len(_orphan_preview) - 10} more")
        _name_predicted_keeps(logger, _predicted_keeps)
    if _dryrun_lock:
        _name_predicted_shared_keeps(logger, _dryrun_lock, plan, apm_dir, project_root)

    if _dryrun_lock and plan.should_install_apm:
        from apm_cli.install.frozen_retirement import preview_executable_retirements

        # Deny wins (#3944, #4043): install would remove these packages' deployed
        # executables; the preview removes nothing.
        retirements = preview_executable_retirements(
            _dryrun_lock, apm_dir, no_policy=no_policy, scope=scope
        )
        if retirements:
            logger.progress(
                f"Executables that would be retired (decision changed since apm.lock.yaml): "
                f"{len(retirements)}"
            )
            for source, surfaces in retirements:
                logger.progress(f"  - {source}")
                for surface in surfaces:
                    logger.progress(f"      {surface}")

    _render_hook_retirements(logger, plan.hook_retirements, project_root, scope)

    if _dryrun_lock and plan.should_install_mcp and project_root is not None:
        from apm_cli.install.mcp.retired_destinations import preview_retired_mcp_moves

        retired_preview = preview_retired_mcp_moves(
            _dryrun_lock,
            project_root,
            declared=plan.selected_mcp_dependencies,
            target_runtimes=plan.mcp_target_runtimes,
            kept=plan.mcp_kept_roots,
        )
        for retired, names in retired_preview.moves.items():
            logger.progress(f"MCP servers that would move from {retired} to .mcp.json:")
            for name in names:
                logger.progress(f"  - {name}")
        for retired, names in retired_preview.removals.items():
            logger.progress(f"MCP servers that would be removed from {retired}:")
            for name in names:
                logger.progress(f"  - {name}")

    cleanup_pending = False
    if not selected_apm_dependencies and local_cleanup_pending and _dryrun_lock:
        try:
            cleanup_pending = local_cleanup_pending(_dryrun_lock)
        except (KeyError, TypeError, ValueError) as exc:  # malformed ledger state
            logger.verbose_detail(f"Local cleanup preview skipped: {exc}")
    if selected_apm_dependencies or cleanup_pending:
        logger.dry_run_notice(
            "Stale-file cleanup (renames within a package or in the project's "
            ".apm/ content) and same-name skill winners are not previewed -- they "
            "require running integration. Run without --dry-run to apply."
        )


def _render_mcp_dependencies(
    logger, plan, project_root: Path | None, *, no_policy: bool = False
) -> None:
    """The MCP servers the install would configure, and any user-wide config (#7323)."""
    if not plan.selected_mcp_dependencies:
        return
    logger.progress(f"MCP dependencies ({plan.mcp_dependency_count}):")
    for dep in plan.selected_mcp_dependencies:
        logger.progress(f"  - {dep}")
    if plan.mcp_target_runtimes and project_root is not None:
        from apm_cli.install.local_bundle_paths import mcp_writes_admitted
        from apm_cli.install.mcp.user_wide_notice import preview_user_wide_mcp
        from apm_cli.policy.outcome_routing import resolve_trust_policy

        # The bundle route's gate: a block-mode policy refusal writes no MCP config (#7353).
        policy = resolve_trust_policy(
            project_root, consult_policy=not no_policy, announce=False, raise_blocking_errors=False
        )
        if mcp_writes_admitted(list(plan.selected_mcp_dependencies), policy):
            preview_user_wide_mcp(
                logger, plan.selected_mcp_dependencies, plan.mcp_target_runtimes, project_root
            )


def _render_hook_retirements(logger, preview, project_root: Path | None, scope: object) -> None:
    """The real install's retired-hook lines, and each package it cannot preview (#5541)."""
    from pathlib import Path

    from apm_cli.core.remediation import HOOK_RETIREMENTS_NOT_PREVIEWED
    from apm_cli.install.target_filter import retired_hook_lines
    from apm_cli.utils.diagnostics import printable_ascii_text

    if preview is None:
        return
    root = project_root if project_root is not None else Path.home()
    for package, entries in preview.retired:
        logger.hook_entries_retired(package, retired_hook_lines(entries, root, scope))
    remedy = HOOK_RETIREMENTS_NOT_PREVIEWED
    if project_root is None:  # user scope: the remedy applies the user-scope install
        remedy = remedy.with_command("apm install -g")
    for package, reason in preview.not_previewed:
        logger.progress(
            f"Hook retirements for {printable_ascii_text(package)} not previewed: {reason}. "
            f"{remedy.sentence()}"
        )


def _preview_orphan_files(
    lockfile: LockFile, plan: ProspectiveInstallPlan, logger, project_root: Path | None = None
) -> set[str]:
    """Return the deployed files the real install's orphan decision would remove.

    The same owner decision the real install acts on, with the retained
    packages' recorded claims standing in for fresh integration output. A
    targeted install never retires unrelated packages, so it previews none.
    A script a kept hook entry still runs stays, as the real retirement keeps it.
    """
    from pathlib import Path

    from apm_cli.install.orphans import DeploymentClaims, OrphanOperation, decide_orphan_removal
    from apm_cli.install.phases.cleanup import preview_held_scripts

    if plan.only_packages:
        return set()
    decision = decide_orphan_removal(
        operation=OrphanOperation.INSTALL,
        roots=(),
        candidate_universe=lockfile,
        installed_paths=None,
        resolved_keys=None,
        intended=plan.intended_dependency_keys,
        materialized=None,
        reachability=None,
        retired_roots=(),
        deployment_claims=DeploymentClaims(live_files=None, retained={}),
    )
    for path in sorted({path for files in decision.claimed_files.values() for path in files}):
        logger.verbose_detail(kept_note(path, "still deployed by a remaining package"))
    removed = {path for files in decision.removed_files.values() for path in files}
    root = project_root if project_root is not None else Path.home()
    held = preview_held_scripts(lockfile, decision.removed_files, root, project_root is None)
    return removed - held


def _kept_orphans(
    lockfile: LockFile, orphans: set[str], apm_dir: Path, project_root: Path | None
) -> dict[str, str]:
    """The *orphans* the real install's cleanup would keep, with its verdict (R132c).

    The cleanup owner decides, read-only; its own evidence notes are not shown.
    """
    from pathlib import Path

    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.integration.cleanup_verdict import predicted_keeps
    from apm_cli.utils.diagnostics import DiagnosticCollector

    return predicted_keeps(
        lockfile,
        orphans,
        project_root if project_root is not None else Path.home(),
        get_lockfile_path(apm_dir).parent,
        user_scope=project_root is None,
        diagnostics=DiagnosticCollector(),
    )


def _name_predicted_keeps(logger, kept: dict[str, str]) -> None:
    """Name each predicted keep once, in the real run's words with "Would keep"; exit stays 0."""
    from apm_cli.integration.cleanup_verdict import kept_file_line

    for path, verdict in sorted(kept.items()):
        logger.warning(kept_file_line(path, verdict, predicted=True))


def _name_predicted_shared_keeps(logger, lockfile, plan, apm_dir, project_root) -> None:
    """Predict the real run's entry-level keep in a config both scopes use (R143a)."""
    from pathlib import Path

    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.integration._hook_dropped_targets import shared_edited_entry_lines
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_shared_scope import _dependency_markers
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    if plan.only_packages:
        return
    user = project_root is None
    modules = get_lockfile_path(apm_dir).parent / "apm_modules"
    markers: set[str] = set()
    intended = plan.intended_dependency_keys  # rebuilt on every access: read it once
    for key, locked in lockfile.dependencies.items():
        if key not in intended and locked.local_path != ".":
            markers |= _dependency_markers(locked, modules)
    targets = [
        target
        for name in _MERGE_HOOK_TARGETS
        if name in KNOWN_TARGETS
        if (target := scoped_profile_or_none(KNOWN_TARGETS[name], user_scope=user))
    ]
    root = Path.home() if user else project_root
    for line in shared_edited_entry_lines(
        root, None, targets, user_scope=user, markers=frozenset(markers), predicted=True
    ):
        logger.warning(line)


class _ContextView:
    """The install context as the overlay owner reads it, with the preview's own fields
    over it: every other attribute (scope, project root, the frozen flag its one reader
    reads) is the context's, and what the owner records stays on the view."""

    def __init__(self, ctx, **fields) -> None:
        self.__dict__.update(fields)
        self._ctx = ctx

    def __getattr__(self, name: str):
        return getattr(self._ctx, name)


def preview_personal_mcp(ctx, apm_package, logger, install_mcp: bool) -> None:
    """Name in a dry run the MCP servers its personal harnesses would not get (#6608 R9):
    the overlay owner's own selection, read-only under the preview seam (its mode, git,
    unreadable-record, CI and --frozen rules), then the one emitter. A run with no MCP
    server to name never enters the seam: its audit hook cannot be removed (#5541)."""
    if not install_mcp or apm_package is None or not apm_package.get_mcp_dependencies():
        return
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.harness_overlay import select_personal_targets
    from apm_cli.install.overlay_withhold import name_personal_mcp
    from apm_cli.integration import write_seam

    view = _ContextView(
        ctx,
        apm_package=apm_package,
        logger=logger,
        install_mcp=install_mcp,
        target_override=ctx.target or ctx.runtime,
    )
    with write_seam.previewing():
        harnesses = select_personal_targets(view, user_scope=ctx.scope is InstallScope.USER)
    name_personal_mcp(view, harnesses)
