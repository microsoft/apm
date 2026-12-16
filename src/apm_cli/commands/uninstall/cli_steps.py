"""The uninstall command's link pinning, host scope, lock-row and LSP cleanup steps.

Moved out of ``commands/uninstall/cli.py`` unchanged to keep that module within its
line budget; ``cli`` imports them back.
"""

import builtins
import contextlib
import sys
import traceback
from pathlib import Path
from typing import Any

from apm_cli.commands.uninstall.local_reanchor import (
    _plan_reanchor_or_exit as _plan_reanchor_or_exit,
)
from apm_cli.commands.uninstall.local_reanchor import (
    _refuse_unverifiable_local_survivors as _refuse_unverifiable_local_survivors,
)
from apm_cli.commands.uninstall.still_needed import (
    _locked_parent_label as _locked_parent_label,
)
from apm_cli.deps.lockfile import lockfile_parent_identity as lockfile_parent_identity

from ...models.apm_package import APMPackage


def _refuse_moved_user_root(paths, logger, *, user_scope: bool) -> None:
    """Stop with the honest limit when recorded files sit under an earlier user root.

    No ``apm install`` repair is offered: none converges for this shape yet (#5928).
    """
    from ...integration.user_root_paths import moved_user_root_lines

    lines = moved_user_root_lines(list(paths)) if user_scope else []
    if not lines:
        return
    logger.error("Uninstall stopped: " + lines[0])
    for line in lines[1:]:
        logger.error(line)
    logger.progress("No APM writes were made.")
    sys.exit(1)


def _enter_user_link_policy(ctx, global_: bool) -> None:
    """Enter the -g link policy for the command; its preflight pins close at its end (R-5720)."""
    from ...integration.targets import user_scope_link_policy
    from ...utils.path_security import close_preflight_link_pins

    ctx.with_resource(user_scope_link_policy(global_))
    ctx.call_on_close(close_preflight_link_pins)


def _pin_recorded_links(
    lockfile, dependency_keys, deploy_root, kept_paths, *, user_scope: bool
) -> str | None:
    """R-5720-preflight: judge every link on the paths this uninstall removes, before any
    change. -g pins the user-owned ones; a project refuses any link below its root (A2)."""
    from ...core.deployment_ledger import DeploymentLedgerCodec
    from ...utils.path_security import link_below_root_refusal, pin_user_links_before_changes

    if lockfile is None or not dependency_keys:
        return None
    paths = DeploymentLedgerCodec.cleanup_snapshot(lockfile, dependency_keys).paths
    paths = [path for path in paths if "://" not in path and path not in kept_paths]
    root = Path(deploy_root)
    if not user_scope:
        return link_below_root_refusal(root, (p for p in paths if not Path(p).is_absolute()))
    return pin_user_links_before_changes(root / path for path in paths)


def _enter_manifest_host_scope(stack: contextlib.ExitStack, data: dict, logger) -> None:
    """Parse declarations under the manifest's host and contract, as ``apm install`` did.

    Shorthand resolves against the manifest's ``default_host`` (req-mf-019,
    #3843), so ``apm uninstall acme/x`` finds the ``gitlab.com/acme/x`` lock
    entry; and a manifest naming a newer OpenAPM minor keeps ignoring fields
    this APM does not know (#6625), so its dependencies stay selectable.
    """
    from ...models.dependency.manifest_host import manifest_host_scope_for
    from ...models.manifest_contract import interpreting_manifest

    try:
        scope = manifest_host_scope_for(data)
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)
    stack.enter_context(scope)
    stack.enter_context(interpreting_manifest(data))


def _refuse_unwritable_lockfile(lockfile, lockfile_path, removed_keys) -> None:
    """Refuse before scripts, deletions or apm.yml edits when the lock cannot be rewritten."""
    from ...deps.lockfile import refuse_lockfile_before_mutation

    refuse_lockfile_before_mutation(
        lockfile,
        lockfile_path,
        would_mutate=any(lockfile.get_dependency(key) for key in removed_keys)
        if lockfile
        else False,
    )


def _with_orphans(removed_keys: builtins.set, orphans: Any) -> builtins.set:
    """Add the removed packages' orphans to *removed_keys* in place and return it."""
    removed_keys.update(orphans)
    return removed_keys


def _pop_lock_rows(lockfile, keys, removed_rows: dict) -> bool:
    """Pop each locked *keys* row into *removed_rows*; return whether any was."""
    popped = False
    for key in keys:
        if key in lockfile.dependencies:
            removed_rows[key] = lockfile.dependencies.pop(key)
            popped = True
    return popped


def _gate_denied_package_keys(
    apm_package: Any, lockfile: Any, modules_dir: Any, deploy_root: Any, user_scope: bool
) -> dict[str, str]:
    """Survivors the org policy now denies, with why, from the gate retirement owner (#4446)."""

    from ...install.exec_gate import gate_retirements
    from ...install.lsp.integration import has_recorded_lsp_state

    if apm_package is None or not has_recorded_lsp_state(lockfile):
        return {}

    retirements = gate_retirements(
        lockfile, Path(modules_dir), apm_package, Path(deploy_root), user_scope=user_scope
    )
    return dict(retirements.denied_packages) if retirements is not None else {}


def _cleanup_stale_lsp(
    *,
    apm_package: Any,
    manifest_path: Any,
    lockfile: Any,
    lockfile_path: Any,
    modules_dir: Any,
    deploy_root: Any,
    user_scope: bool,
    logger: Any,
    command: str = "Uninstall",
) -> tuple[bool, Exception | None]:
    """Reconcile LSP state after uninstall or prune and render an actionable failure.

    The post-removal manifest is loaded here when MCP cleanup did not already
    load it, so LSP-only scopes reconcile too (#4045, #3768). ``apm prune``
    calls it for the packages it removes (#5250).
    """
    try:
        from ...install.lsp.integration import (
            has_recorded_lsp_state,
            reconcile_lsp_after_uninstall,
        )

        if apm_package is None and has_recorded_lsp_state(lockfile):
            apm_package = APMPackage.from_apm_yml(manifest_path)
        updated = reconcile_lsp_after_uninstall(
            excluded_package_keys=_gate_denied_package_keys(
                apm_package, lockfile, modules_dir, deploy_root, user_scope
            ),
            apm_package=apm_package,
            lockfile=lockfile,
            lock_path=lockfile_path,
            modules_dir=modules_dir,
            project_root=deploy_root,
            user_scope=user_scope,
            logger=logger,
        )
        return updated, None
    except Exception as cleanup_error:
        recovery_command = "apm install --global" if user_scope else "apm install"
        logger.error(
            f"{command} incomplete: package removal completed, but LSP cleanup "
            f"failed: {cleanup_error}. Fix the LSP config path, then run "
            f"'{recovery_command}' to reconcile stale entries."
        )
        logger.verbose_detail(traceback.format_exc().rstrip())
        return False, cleanup_error
