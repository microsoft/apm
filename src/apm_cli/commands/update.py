"""``apm update`` -- refresh APM dependencies to the latest matching refs.

This is the package-manager convention popularised by ``cargo update``,
``poetry update``, ``bundle update``, and ``npm update`` -- the verb is
about the dependency graph, not about updating the CLI binary itself.
The CLI self-updater lives at ``apm self-update`` (see
:mod:`apm_cli.commands.self_update`); when this command runs outside an
``apm.yml`` project it forwards to the self-updater as a deprecated
back-compat shim for one release (see ``update()`` below).

What it does
------------
``apm update`` is conceptually equivalent to ``apm install --update``
**plus** an interactive plan-and-confirm gate:

1. Run resolve to discover which deps would change.
2. Render a structured plan (``[~]`` updated, ``[+]`` added,
   ``[-]`` removed) that names every dep, the ref/SHA transition, and
   the deployed files at risk.
3. Prompt ``Apply these changes? [y/N]`` -- default **No**, mirroring
   the security framing in the public response on issue #1203.
4. On ``y``: continue the install pipeline (download + integrate +
   lockfile rewrite).  On ``N`` / ``--dry-run``: exit cleanly with no
   on-disk mutations.  In no-TTY mode, ref changes fail closed; an
   unchanged locked graph may still restore a wholly absent package cache
   without prompting.

Flags
-----
* ``--yes``/``-y`` -- skip the prompt (CI / automation).
* ``--dry-run``    -- render the plan and exit without prompting.
* ``--verbose``/``-v`` -- show unchanged deps in the plan and pipeline
  diagnostics.
* ``--global``/``-g`` -- refresh user-scope dependencies under
  ``$APM_HOME`` (default ``~/.apm``) instead of the current project (mirrors
  ``apm install -g``).
* ``[PACKAGES]...`` -- positional names to refresh only those
  dependencies; omit to refresh everything.
* ``--force`` -- overwrite locally-authored files and deploy despite
  critical security findings; does not bypass upstream ref resolution.
* ``--parallel-downloads`` -- max concurrent package downloads
  (0 disables parallelism).
* ``--target``/``-t`` -- agent harness(es) to deploy to; comma-separated
  for multiple targets. The generated command help lists every accepted
  value. Overrides ``apm.yml targets:``, the saved config target, and
  auto-detection.
* ``--legacy-skill-paths`` -- keep per-client skill paths instead of
  ``.agents/skills/`` (env fallback: ``APM_LEGACY_SKILL_PATHS``).

These flags make ``apm update`` a strict superset of the deprecated
``apm deps update`` (issue #1525). ``apm install --update`` remains the
swiss-army-knife escape hatch for the rest of the install surface.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import click

from apm_cli.core.remediation import (
    CLI_BINARY_OUTDATED,
    UPDATE_UNDECLARED_PACKAGE,
    USER_MANIFEST_MISSING,
)
from apm_cli.core.scope import manifest_file
from apm_cli.utils import interactive

from ..core.auth import AuthResolver
from ..core.command_logger import InstallLogger
from ..core.deprecations import UPDATE_REFRESHES_DEPENDENCIES, deprecation_message
from ..core.target_catalog import target_help_fragment
from ..core.target_detection import TargetParamType, merge_repeated_target_option
from ..deps.github_downloader import GitHubPackageDownloader
from ..deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from ..deps.revision_pins import (
    RemoteRefDownloader,
    RevisionPinResolutionError,
    RevisionPinResolutionResult,
    RevisionPinUpdate,
    apply_revision_pin_updates,
    render_revision_pin_update_plan,
    resolve_revision_pin_updates,
)
from ..install.errors import (
    AuthenticationError,
    DirectDependencyError,
    FrozenInstallError,
    PolicyViolationError,
    RequiredIntegrationError,
    reject_manifest_before_write,
)
from ..install.helpers.gitattributes import keeps_generated_marking
from ..install.locking import serialized_lifecycle
from ..install.lsp.integration import LspPreflight
from ..install.plan import UpdatePlan, primitive_change_details, render_plan_text
from ..utils.console import _rich_echo, _rich_error, _rich_info, _rich_success, _rich_warning
from ._helpers import (
    UnknownPackageError,
    discover_project_manifest,
    explicit_policy_option,
    refuse_home_manifest,
    resolve_requested_packages,
    trust_transitive_mcp_option,
)
from ._update_json import FORMAT_META, json_failure_boundary
from ._update_report import CONSENT_REQUIRED, active_observer

if TYPE_CHECKING:
    from ..core.command_logger import CommandLogger
    from ..core.scope import InstallScope
    from ..core.target_detection import EffectiveTargetDecision
    from ..deps.lockfile import LockFile
    from ..models.dependency.reference import DependencyReference
    from ..native_plugins.scopes import NativeRoutes


@dataclass
class _UpdateRunState:
    """Mutable state shared with the install plan callback."""

    plan: UpdatePlan | None = None
    proceeded: bool = False
    revision_pins_applied: bool = False
    cache_rehydration_requested: bool = False
    pre_update_fired: bool = False
    # Missing or stale apm_modules copies this run must restore (#6441); the
    # request above also lets an approval-only reconciliation proceed.
    cache_restore_required: bool = False
    gate_retirement: bool = False
    pin_repairs: tuple[Any, ...] = ()


def _render_update_completion_summary(
    *,
    installed: int,
    changed: int,
    removed: int = 0,
    revision_pin_updates: list[Any],
    plan_state: _UpdateRunState,
    exec_reconcile_required: bool,
    restored_provenance: bool,
    logger: CommandLogger,
) -> None:
    """Render the final update outcome summary after all writes commit."""
    applied = bool(installed) and changed > 0
    dep_noun = "dependency" if changed == 1 else "dependencies"
    if applied and revision_pin_updates:
        count = len(revision_pin_updates)
        pin_noun = "pin" if count == 1 else "pins"
        _rich_success(
            f"Updated {changed} APM {dep_noun} and {count} revision {pin_noun} in apm.yml."
        )
    elif applied:
        _rich_success(f"Updated {changed} APM {dep_noun}.")
    elif removed:
        removed_noun = "dependency" if removed == 1 else "dependencies"
        _rich_success(f"Removed {removed} APM {removed_noun}.")
    elif plan_state.cache_rehydration_requested and installed:
        logger.success(
            _no_ref_change_summary(
                exec_reconcile_required or plan_state.gate_retirement,
                restored_provenance,
            ),
            symbol="check",
        )
    elif revision_pin_updates:
        count = len(revision_pin_updates)
        noun = "pin" if count == 1 else "pins"
        _rich_success(f"Updated {count} revision {noun} in apm.yml.")
    elif plan_state.pin_repairs:
        _report_pin_repairs(plan_state.pin_repairs, " No dependency changes were applied.")
        return
    else:
        _rich_success("No dependency changes were applied.")

    # Every other outcome line still reports what the pin repairs did, so a
    # failed pins write is never hidden behind a revision-pin summary.
    if plan_state.pin_repairs:
        _report_pin_repairs(plan_state.pin_repairs, "")


def _count_removal_only_changes(plan: UpdatePlan, lock_path: Path, installed: int) -> int:
    """Count committed removals when the update materialized no packages."""
    if installed:
        return 0

    removed_keys = {entry.dep_key for entry in plan.entries if entry.action == "remove"}
    if not removed_keys:
        return 0

    from apm_cli.deps.lockfile import LockFile

    lockfile = LockFile.read(lock_path)
    return len(removed_keys.difference(lockfile.dependencies)) if lockfile else 0


def _report_pin_repairs(staged: tuple[Any, ...], suffix: str) -> None:
    """Report the pin repairs the commit actually saved, and any it could not."""
    from apm_cli.marketplace.version_pins import committed_ref_pin_repairs

    saved = len(committed_ref_pin_repairs())
    failed = len(staged) - saved
    if saved:
        noun = "pin" if saved == 1 else "pins"
        _rich_success(f"Repaired {saved} marketplace ref {noun}.{suffix}")
    if failed > 0:
        noun = "repair" if failed == 1 else "repairs"
        _rich_warning(
            f"Could not save {failed} marketplace ref pin {noun}; the conflicting pins are "
            "unchanged, so the next resolution refuses them again."
        )
        if suffix:
            _rich_success(suffix.strip())


def _render_pin_repairs_plan(repairs: tuple[Any, ...]) -> str:
    """Render staged marketplace ref-pin repairs as an ASCII plan."""
    if not repairs:
        return ""
    lines = ["Marketplace ref pin repairs:"]
    for repair in repairs:
        label = f"{repair.plugin_name}@{repair.marketplace_name}"
        if repair.version:
            label = f"{label} ({repair.version})"
        if repair.conflicting_pins:
            conflicts = ", ".join(f"{alias}={ref}" for alias, ref in repair.conflicting_pins)
            lines.append(
                f"  [~] {label}: replace conflicting legacy pins ({conflicts}) -> {repair.new_ref}"
            )
        elif repair.previous_ref:
            lines.append(f"  [~] {label}: update ref pin {repair.previous_ref} -> {repair.new_ref}")
        else:
            lines.append(f"  [~] {label}: repair ref pin -> {repair.new_ref}")
    return "\n".join(lines)


def _stdin_is_tty() -> bool:
    """Return True only when stdin is connected to a real terminal.

    A non-TTY stdin (CI, piped, redirected) means we cannot safely
    prompt for confirmation -- ``apm update`` aborts with guidance to
    re-run with ``--yes``.
    """
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _module_cache_needs_rehydration(
    lockfile: LockFile | None,
    modules_dir: Path,
    keys: frozenset[str] | None = None,
) -> bool:
    """Return whether a locked dependency tree (or only *keys*) has no materialized cache."""
    if lockfile is None:
        return False
    has_locked_dependency = False
    for key, dependency in lockfile.dependencies.items():
        if key == "." or (keys is not None and key not in keys):
            continue
        has_locked_dependency = True
        install_path = dependency.to_dependency_ref().get_install_path(modules_dir)
        if install_path.exists():
            return False
    return has_locked_dependency


def _missing_copy_keys(lockfile: LockFile | None, modules_dir: Path) -> frozenset[str]:
    """The locked keys whose copy is not materialized under *modules_dir*."""
    if lockfile is None:
        return frozenset()
    return frozenset(
        key
        for key, dependency in lockfile.dependencies.items()
        if key != "." and not dependency.to_dependency_ref().get_install_path(modules_dir).exists()
    )


def _selected_copies_need_restore(
    lockfile: LockFile | None,
    only_packages: list[str] | None,
    selected_keys: frozenset[str],
    missing: frozenset[str],
    contradicting: frozenset[str],
) -> bool:
    """Whether any copy this run installs was missing or stale before it ran.

    *selected_keys* is install's effective selection (a named update's resolved
    subtree, with subdirectory parents and shared children); *missing* and
    *contradicting* were found before install, which restores copies while it
    resolves. A named update never touches the others, so their copies stay
    as found; an unnamed update installs them all.
    """
    if not only_packages:
        return True
    locked = lockfile.dependencies if lockfile is not None else {}
    selected = frozenset(key for key in selected_keys if key != "." and key in locked)
    return bool(selected & (missing | contradicting))


def _locked_copy_contradicts_lock(lockfile: LockFile | None, modules_dir: Path) -> frozenset[str]:
    """The locked keys whose materialized package no longer matches its
    ``content_hash`` (empty, so falsy, when every copy matches).

    An update with no ref change still runs install when a copy contradicts
    the lock, so install's locked-source verdict
    (:func:`~apm_cli.install.source_helpers.locked_content_mismatch`) re-fetches
    it or refuses, as ``apm install``, ``--frozen`` and ``audit --ci`` do (#4385).
    """
    if lockfile is None:
        return frozenset()
    from apm_cli.install.source_helpers import locked_content_mismatch

    found: set[str] = set()
    for key, dependency in lockfile.dependencies.items():
        # Local packages re-copy from their source on every install, so their
        # copy carries no locked-source verdict (as audit's replay skips them).
        if key == "." or not dependency.content_hash or dependency.source == "local":
            continue
        install_path = dependency.to_dependency_ref().get_install_path(modules_dir)
        if install_path.is_dir() and locked_content_mismatch(
            key, dependency, install_path, lockfile=lockfile
        ):
            found.add(key)
    return frozenset(found)


def _executables_need_reconcile(
    lockfile: LockFile | None,
    modules_dir: Path,
    scope: InstallScope,
    apm_package: Any,
) -> bool:
    """Return whether a recorded executables decision no longer holds (#3958).

    Lets the no-change short-circuit still run the install gate after an
    ``apm approve`` / ``apm deny`` so it deploys or retires executables.
    """
    if lockfile is None:
        return False
    from apm_cli.core.scope import InstallScope as _Scope
    from apm_cli.core.scope import get_deploy_root, get_manifest_path, manifest_root
    from apm_cli.install.exec_gate import lock_exec_decisions_stale
    from apm_cli.integration.targets import resolve_audit_targets

    def _policy() -> Any:
        from apm_cli.install.exec_gate import ExecPolicyUnavailable
        from apm_cli.policy.outcome_routing import classify_project_policy

        route = classify_project_policy(
            manifest_root(get_deploy_root(scope), user_scope=scope is _Scope.USER)
        )
        # A blocking or unresolved outcome fails toward running the install
        # gate, which routes the same outcome and reports it.
        if route.blocks or route.unresolved:
            raise ExecPolicyUnavailable(route.outcome)
        return route.policy

    return lock_exec_decisions_stale(
        lockfile,
        modules_dir,
        get_manifest_path(scope),
        policy_provider=_policy,
        targets=resolve_audit_targets(
            get_deploy_root(scope), user_scope=scope is _Scope.USER, lockfile=lockfile
        ),
        fallback_allow_executables=getattr(apm_package, "allow_executables", None),
    )


def _gate_retirements_pending(
    lockfile: LockFile | None, modules_dir: Path, scope: InstallScope, apm_package: Any
) -> bool:
    """Whether the current gates no longer allow something deployed (#4444, #4445).

    Asked once the resolver restaged local packages, so a changed local
    definition is judged as install judges it: a policy-denied dependency or
    a server install's MCP admission now parks also runs the install gate,
    which refuses or retires it.
    """
    from apm_cli.core.scope import InstallScope as _Scope
    from apm_cli.core.scope import get_deploy_root
    from apm_cli.install.exec_gate import gate_retirements

    try:
        retirements = gate_retirements(
            lockfile,
            modules_dir,
            apm_package,
            get_deploy_root(scope),
            user_scope=scope is _Scope.USER,
        )
    except (OSError, ValueError):
        return False
    # An unresolved or blocking org policy is the policy preflight's outcome.
    return retirements is not None and any(retirements)


def _reconcile_note(exec_reconcile_required: bool, gate_retirement: bool) -> str | None:
    """The info line for an update that reconciles deployed state without moving refs."""
    from apm_cli.install.deploy_replay_state import settled_interrupted_commit

    if settled_interrupted_commit():  # its after-commit steps never ran (#7007)
        return "Finishing an interrupted update: completing its committed deployment."
    if gate_retirement:
        return "Re-checking deployed items against the current gates, as install does."
    if exec_reconcile_required:
        return (
            "Executables approvals changed since the last install; "
            "reconciling deployed executables."
        )
    return None


def _enforce_policy_without_changes(
    apm_package: Any,
    scope: InstallScope,
    logger: InstallLogger,
    dry_run: bool,
    verified_sources: Any = None,
) -> None:
    """Apply org policy to the declared dependencies when an update changes nothing.

    A marketplace declaration is judged as the verified source its resolution
    selected, as install judges it (#6321).
    """
    from apm_cli.core.scope import InstallScope as _Scope
    from apm_cli.core.scope import get_deploy_root, manifest_root
    from apm_cli.install.pipeline_entry import enforce_declared_policy

    from ..models.dependency.replacement import project_manifest_dependencies
    from ..policy.mcp_version_pinning import mcp_policy_subjects

    mcp_subjects = mcp_policy_subjects(apm_package.get_all_mcp_dependencies(), apm_package)
    enforce_declared_policy(
        manifest_root(get_deploy_root(scope), user_scope=scope is _Scope.USER),
        list(project_manifest_dependencies(apm_package)),
        mcp_subjects or None,
        logger,
        dry_run=dry_run,
        verified_sources=verified_sources,
    )


def _build_revision_pin_downloader() -> RemoteRefDownloader:
    """Build the downloader used for authoritative revision-pin ref checks."""
    return GitHubPackageDownloader(auth_resolver=AuthResolver())


def _resolve_and_stage_revision_pin_updates(
    *,
    all_declared_deps: list[DependencyReference],
    only_packages: list[str] | None,
    logger: InstallLogger,
    downloader: RemoteRefDownloader | None = None,
    max_workers: int = 4,
) -> RevisionPinResolutionResult:
    """Resolve SHA pins and stage their in-memory references for the plan.

    The passed dependency references belong to a staged APMPackage copy, not to
    the object parsed from disk. Mutating them lets the install pipeline resolve
    against the new SHAs after the user's consent decision while dry-run and
    decline paths leave the original manifest model untouched.
    """
    from git.exc import GitCommandError

    only_set = set(only_packages) if only_packages is not None else None
    logger.progress("Checking upstream for revision-pin freshness...", symbol="running")

    try:
        # Authoritative round-trip (intentional, do NOT short-circuit): this
        # bounded ls-remote pass resolves the latest annotated-tag SHA only to
        # build the plan and rewrite apm.yml. The subsequent install pipeline
        # independently re-resolves the freshly-written pin against upstream
        # before downloading. Threading the SHA resolved here into install
        # would collapse the authoritative-upstream fence.
        resolution = resolve_revision_pin_updates(
            all_declared_deps,
            downloader or _build_revision_pin_downloader(),
            only_packages=only_set,
            max_workers=max_workers,
        )
    except RevisionPinResolutionError as e:
        logger.revision_pin_resolution_failed(e)
        sys.exit(1)
    except (GitCommandError, OSError) as e:
        logger.error(f"Failed to resolve revision pins: {e}")
        if not logger.verbose:
            logger.info("Run with --verbose for detailed diagnostics.")
        sys.exit(1)

    logger.revision_pins_retained(resolution.skips)

    updates_by_key = {update.dep_key: update for update in resolution.updates}
    for dep_ref in all_declared_deps:
        update = updates_by_key.get(dep_ref.get_unique_key())
        if update is not None:
            dep_ref.reference = update.new_sha
    return resolution


def _annotate_lockfile_revision_tags(project_root: Path, updates: list[RevisionPinUpdate]) -> None:
    """Record resolved annotated tag names for updated SHA pins in the lockfile."""
    if not updates:
        return
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lockfile_path = get_lockfile_path(project_root)
    lockfile = LockFile.read(lockfile_path)
    if lockfile is None:
        raise RuntimeError("Could not record revision-pin tags: apm.lock.yaml was not written")

    changed = False
    for update in updates:
        locked = lockfile.get_dependency(update.dep_key)
        if locked is None:
            raise RuntimeError(
                f"Could not record revision-pin tag for {update.display_name}: missing lockfile entry"
            )
        if (locked.resolved_commit or "").lower() != update.new_sha.lower():
            raise RuntimeError(
                f"Could not record revision-pin tag for {update.display_name}: "
                "lockfile SHA does not match updated manifest"
            )
        if locked.resolved_tag != update.tag:
            locked.resolved_tag = update.tag
            changed = True
    if changed:
        lockfile.save(lockfile_path)


def _pipeline_native_route(
    result: Any, target_decision: Any, target: Any
) -> tuple[NativeRoutes, frozenset[str], Any]:
    """What this run's install pipeline decided for the native route (#7419).

    The keys it routed natively with their harnesses (#7465), the keys whose
    sources it processed (not the whole graph recorded before the --only
    filter), and the command's target.
    """
    from apm_cli.native_plugins.scopes import native_routes

    return (
        native_routes(getattr(result, "claude_native_keys", None)),
        frozenset(getattr(result, "package_types", None) or ()),
        target_decision.value if target_decision is not None else target,
    )


def _update_native_keys(
    native_route: tuple[NativeRoutes, frozenset[str], Any], locked_keys: NativeRoutes
) -> NativeRoutes:
    """A processed row is decided by this run alone; every other row by the lock."""
    from apm_cli.native_plugins.scopes import native_routes

    routed, processed, _target = native_route
    kept = {key: harnesses for key, harnesses in locked_keys.items() if key not in processed}
    return native_routes(routed, kept)


def _run_mcp_lsp_integration(
    *,
    scope: InstallScope,
    project_root: Path,
    existing_lock: LockFile | None,
    lock_path: Path,
    target_decision: EffectiveTargetDecision | None,
    diagnostics: Any,
    logger: InstallLogger,
    verbose: bool,
    executable_context: tuple[dict[str, dict[str, bool]] | None, bool] = (None, False),
    force: bool = False,
    trust_transitive_mcp: bool = False,
    native_route: tuple[NativeRoutes, frozenset[str], Any] = (
        MappingProxyType({}),
        frozenset(),
        None,
    ),
) -> None:
    """Reconcile MCP and LSP servers against the current apm.yml.

    ``apm update`` calls ``_install_apm_dependencies`` directly rather than
    going through ``_install_apm_packages`` (see ``commands/install.py``),
    so it must separately run the same MCP/LSP integration that helper
    performs. Mirrors ``_install_apm_packages``'s ordering: clear the
    apm.yml parse cache, re-parse the on-disk manifest (revision pins are
    already applied by this point), then reconcile MCP and LSP servers.
    """
    from apm_cli.core.scope import InstallScope, get_modules_dir
    from apm_cli.install.lsp import run_lsp_integration
    from apm_cli.install.lsp.integration import lsp_target_config, prepare_lsp_integration
    from apm_cli.install.mcp import journal_mcp_writes, run_mcp_integration
    from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache
    from apm_cli.policy.install_preflight import PolicyBlockError

    clear_apm_yml_cache()
    apm_package = APMPackage.from_apm_yml(manifest_file(Path(".")))
    effective_target = target_decision.value if target_decision is not None else None

    old_mcp_servers: set = set()
    old_mcp_configs: dict = {}
    old_mcp_provenance: dict = {}
    old_mcp_target_servers: dict = {}
    if existing_lock:
        old_mcp_servers = set(existing_lock.mcp_servers)
        old_mcp_configs = dict(existing_lock.mcp_configs)
        old_mcp_provenance = dict(existing_lock.mcp_config_provenance)
        old_mcp_target_servers = dict(existing_lock.mcp_target_servers)

    apm_modules_path = get_modules_dir(scope)
    user_scope = scope is InstallScope.USER
    # A row this run's install pipeline resolved is decided by that run alone (its
    # routed keys, added and re-keyed rows included); every other locked row by the
    # lock update already holds: a plugin install parked contributes no MCP or LSP server
    # here either (#7419). No lock is read again.
    from apm_cli.install.plan_admission import command_targets
    from apm_cli.native_plugins.scopes import declared_selections, locked_native_keys

    native_keys = _update_native_keys(
        native_route,
        locked_native_keys(
            existing_lock,
            apm_modules_path,
            command_targets(
                apm_package, project_root, user_scope=user_scope, explicit=native_route[2]
            ),
            lambda: declared_selections(
                existing_lock,
                project_root,
                apm_modules_path,
                apm_package.get_apm_dependencies(),
                apm_package.get_dev_apm_dependencies(),
            ),
        ),
    )
    # Declared LSP without a capable target fails before any MCP write (#3727).
    apm_config = lsp_target_config(apm_package)
    prepared_lsp = prepare_lsp_integration(
        apm_package=apm_package,
        apm_modules_path=apm_modules_path,
        lock_path=lock_path,
        project_root=project_root,
        should_install=True,
        logger=logger,
        existing_lock=existing_lock,
        user_scope=user_scope,
        target_context=(apm_config, effective_target, scope),
        target_decision=target_decision,
        diagnostics=diagnostics,
        executable_context=executable_context,
        claude_native_keys=native_keys,
    )
    prepared_lsp.require_capable_target()

    try:
        with journal_mcp_writes(project_root, user_scope=user_scope, logger=logger):
            _mcp_count, _mcp_apm_config = run_mcp_integration(
                apm_package=apm_package,
                mcp_deps=apm_package.get_all_mcp_dependencies(),
                apm_modules_path=apm_modules_path,
                lock_path=lock_path,
                old_mcp_servers=old_mcp_servers,
                old_mcp_configs=old_mcp_configs,
                old_mcp_provenance=old_mcp_provenance,
                old_mcp_target_servers=old_mcp_target_servers,
                trust_transitive_mcp=trust_transitive_mcp,
                project_root=project_root,
                user_scope=user_scope,
                should_install=True,
                logger=logger,
                diagnostics=diagnostics,
                verbose=verbose,
                explicit_target=effective_target,
                target_decision=target_decision,
                scope=scope,
                executable_context=executable_context,
                pre_install_lock=existing_lock,
                claude_native_keys=native_keys,
            )
    except PolicyBlockError:
        logger.refusal("MCP server(s) blocked by org policy. MCP configs were NOT written.")
        logger.render_summary()
        sys.exit(1)

    run_lsp_integration(
        apm_package=apm_package,
        apm_modules_path=apm_modules_path,
        lock_path=lock_path,
        existing_lock=existing_lock,
        project_root=project_root,
        user_scope=user_scope,
        should_install=True,
        logger=logger,
        diagnostics=diagnostics,
        target_context=(apm_config, effective_target, scope),
        target_decision=target_decision,
        fail_on_write_error=True,
        effective_allow_executables=executable_context[0],
        effective_allow_resolved=executable_context[1],
        force=force,
        prepared=prepared_lsp,
    )


def _project_manifest() -> tuple[Path | None, Path | None]:
    """The one discovery of the project ``apm update`` acts on (walks up from cwd)."""
    return discover_project_manifest()


def _marking_project_root() -> Path | None:
    """The discovered project, whose lock its .gitattributes block follows (#3207).

    None without a manifest: ``apm update`` then forwards to self-update, which
    no .gitattributes state may block.
    """
    manifest_path, _refused = _project_manifest()
    return manifest_path.parent if manifest_path is not None else None


def _resolve_only_packages(packages: tuple[str, ...], declared: list) -> list[str] | None:
    """Resolve named packages to declared keys, or refuse with exit 1."""
    try:
        return resolve_requested_packages(packages, declared)
    except UnknownPackageError as e:
        _rich_error(f"Package '{e.token}' not found in apm.yml")
        if e.available:
            _rich_info(f"Available: {', '.join(e.available)}", symbol="info")
        else:
            _rich_info(
                "No APM dependencies are declared. "
                + UPDATE_UNDECLARED_PACKAGE.bind(package=shlex.quote(e.token)).sentence(),
                symbol="info",
            )
        sys.exit(1)


def _handle_service_only_update(
    *,
    apm_package: Any,
    scope: InstallScope,
    target: str | list[str] | None,
    dry_run: bool,
    logger: InstallLogger,
    verbose: bool,
    force: bool,
    trust_transitive_mcp: bool = False,
) -> bool:
    """Reconcile service-only manifests and return whether update is complete."""
    if apm_package.has_any_apm_dependencies():
        return False
    from apm_cli.install.deploy_replay_state import settled_interrupted_commit

    if settled_interrupted_commit():
        return False  # a killed run's commit settled: the install pass finishes it (#7007)
    from apm_cli.core.scope import InstallScope, get_apm_dir, get_deploy_root
    from apm_cli.policy.explicit_source import explicit_source_needs_standalone_check

    if explicit_source_needs_standalone_check(apm_package, get_apm_dir(scope)):
        # An update preview can stop before the dependency policy gate (#1925).
        _enforce_policy_without_changes(apm_package, scope, logger, dry_run)

    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    apm_dir = get_apm_dir(scope)
    lock_path = get_lockfile_path(apm_dir)
    existing_lock = LockFile.read(lock_path)
    # An empty manifest can still have package removals to plan and apply.
    if existing_lock and existing_lock.get_package_dependencies():
        return False

    has_services = bool(
        apm_package.get_all_mcp_dependencies()
        or apm_package.get_lsp_dependencies()
        or (existing_lock and (existing_lock.mcp_servers or existing_lock.lsp_servers))
    )
    if not has_services:
        logger.info("No APM dependencies declared in apm.yml -- nothing to update.")
        _explain_local_bundles(scope, apm_package, logger)
        return True
    if dry_run:
        logger.dry_run_notice("would reconcile MCP/LSP configuration; no files written")
        return True

    deploy_root = get_deploy_root(scope)
    target_decision = resolve_package_target_decision(
        deploy_root,
        package=apm_package,
        explicit_target=target,
        user_scope=scope is InstallScope.USER,
    )
    try:
        _run_mcp_lsp_integration(
            scope=scope,
            project_root=deploy_root,
            existing_lock=existing_lock,
            lock_path=lock_path,
            target_decision=target_decision,
            diagnostics=None,
            logger=logger,
            verbose=verbose,
            force=force,
            trust_transitive_mcp=trust_transitive_mcp,
        )
    except RequiredIntegrationError as exc:
        logger.error(str(exc))
        logger.render_summary()
        sys.exit(1)
    logger.success("MCP/LSP configuration reconciled. No APM dependencies to update.")
    _explain_local_bundles(scope, apm_package, logger)
    return True


def _explain_local_bundles(scope: Any, apm_package: Any, logger: InstallLogger) -> None:
    """Name the installed local bundles 'apm update' leaves untouched (#4318)."""
    from apm_cli.install.local_bundle_hook_trust import installed_local_bundles
    from apm_cli.install.outcome import (
        local_bundle_parked_next_step,
        local_bundle_update_next_step,
    )

    names, file_count = installed_local_bundles(scope, apm_package)
    if names or file_count:
        logger.info(local_bundle_update_next_step(names, file_count, scope))
    for slug, exec_types in _parked_local_bundles(scope, apm_package):
        logger.info(local_bundle_parked_next_step(slug, exec_types, scope))


def _parked_local_bundles(scope: Any, apm_package: Any) -> list[tuple[str, tuple[str, ...]]]:
    """Installed local bundles whose executables the current trust still parks (#4441)."""
    from apm_cli.core.scope import get_apm_dir, get_deploy_root, is_user_scope
    from apm_cli.install.local_bundle_pending import pending_bundles
    from apm_cli.security.executables import (
        package_type_approved,
        resolve_project_exec_allow_map,
    )

    allow = resolve_project_exec_allow_map(
        get_deploy_root(scope), apm_package, user_scope=is_user_scope(scope), no_policy=True
    )
    return [
        (bundle.slug, bundle.exec_types)
        for bundle in pending_bundles(
            get_apm_dir(scope), lambda key, kind: package_type_approved(allow, (key,), kind)
        )
    ]


def _no_ref_change_summary(exec_reconciled: bool, provenance_restored: bool) -> str:
    """The success line of an update that reconciled state without moving a ref."""
    if exec_reconciled:
        return "Reconciled executables without changing refs."
    if provenance_restored:
        return "Recorded restored marketplace provenance without changing refs."
    return "Restored dependency cache without changing refs."


def _reverified_lock(lockfile, lock_path: Path, logger, *, dry_run: bool, marketplaces=None):
    """Re-verify locked marketplace provenance before planning; fail closed (#4228).

    *marketplaces* is the root project's ``marketplaces:`` map (``None`` at user
    scope): its names resolve through apm.yml, not a registration (#2903).

    Returns ``(lockfile, restored)``: the lockfile with restored rows applied
    in memory, and their provenance for the lockfile phase. The update's one
    lockfile write records it (``LockfileBuilder`` via
    ``marketplace_provenance``, #4430); a failed update writes nothing.
    """
    from apm_cli.marketplace.catalog_origin import locked_provenance, reverify_locked_provenance
    from apm_cli.marketplace.client import catalog_cache_writes_on_success
    from apm_cli.marketplace.errors import MarketplaceError
    from apm_cli.marketplace.project_marketplaces import bind_project_marketplaces

    rows = lockfile.dependencies if lockfile is not None else {}
    before = {key: locked_provenance(dep) for key, dep in rows.items()}
    try:
        # A refused re-verification leaves the catalog cache unchanged; a
        # completed one persists what it fetched, validators included, and a
        # dry run persists nothing (#4484).
        with (
            bind_project_marketplaces(marketplaces),
            catalog_cache_writes_on_success(commit=not dry_run),
        ):
            restored = reverify_locked_provenance(lockfile, manifest_file(lock_path.parent))
    except MarketplaceError as exc:
        _rich_error(str(exc), symbol="error")
        sys.exit(1)
    for row in restored:
        logger.info(f"Restored marketplace provenance for {row} from its catalog.")
    return lockfile, {
        key: current
        for key, dep in rows.items()
        if (current := locked_provenance(dep)) != before.get(key)
    }


@click.command(
    name="update",
    help="Refresh APM dependencies to the latest matching refs",
)
@click.argument("packages", nargs=-1)
@click.option(
    "--yes",
    "-y",
    "assume_yes",
    is_flag=True,
    default=False,
    help="Skip the confirmation prompt (for CI / automation)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Render the update plan and exit without changing anything",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Show unchanged deps and detailed pipeline diagnostics",
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Refresh dependencies in the APM user home instead of the current project",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help=(
        "Overwrite locally-authored files and deploy despite critical security "
        "findings; does not bypass upstream ref resolution"
    ),
)
@click.option(
    "--parallel-downloads",
    type=int,
    default=4,
    show_default=True,
    help="Max concurrent package downloads (0 to disable parallelism)",
)
@click.option(
    "--check",
    "check_only",
    is_flag=True,
    default=False,
    help=(
        "(Deprecated) Forwarded to 'apm self-update --check' (ignored with --global). "
        "Use 'apm update --dry-run' to preview dependency changes."
    ),
    hidden=True,
)
@click.option(
    "--target",
    "-t",
    type=TargetParamType(preserve_tokens=True),
    multiple=True,
    callback=merge_repeated_target_option,
    default=None,
    help=(
        f"Agent target(s) to update for. {target_help_fragment('update')} "  # noqa: S608
        "Comma-separated for multiple: --target claude,cursor. "
        "Highest-priority entry in the resolution chain "
        "(--target > apm.yml targets: > apm config set target ... > auto-detect)."
    ),
)
@click.option(
    "--legacy-skill-paths",
    "legacy_skill_paths",
    is_flag=True,
    default=False,
    help=(
        "Deploy skill files to per-client paths (e.g. .cursor/skills/) instead of "
        "the shared .agents/skills/ directory. Env: APM_LEGACY_SKILL_PATHS=1."
    ),
)
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    show_default=True,
    expose_value=False,
    callback=lambda ctx, _param, value: ctx.meta.__setitem__(FORMAT_META, value),
    help=(
        "Output format; json writes one versioned document to stdout, never prompts "
        "(applying still needs --yes) and never forwards to 'apm self-update'."
    ),
)
@trust_transitive_mcp_option
@explicit_policy_option
@click.pass_context
@json_failure_boundary
@serialized_lifecycle
@keeps_generated_marking(project_root=_marking_project_root)
def update(
    ctx: click.Context,
    packages: tuple[str, ...],
    assume_yes: bool,
    dry_run: bool,
    verbose: bool,
    global_: bool,
    force: bool,
    parallel_downloads: int,
    check_only: bool,
    target: str | list[str] | None,
    legacy_skill_paths: bool,
    trust_transitive_mcp: bool,
) -> None:
    """Refresh APM dependencies to the latest matching refs.

    Examples:
        apm update                      # Resolve, show plan, prompt, then install
        apm update --dry-run            # Show plan only, do not change anything
        apm update --yes                # Skip the prompt (CI-safe)
        apm update org/pkg-a org/pkg-b  # Refresh only the named packages
        apm update -g                   # Refresh user-scope deps (~/.apm/)
        apm update --policy ./org-policy.yml  # Also enforce a vendored policy
        apm update --dry-run -f json    # Plan as one JSON document
    """
    from apm_cli.core.scope import InstallScope, get_manifest_path
    from apm_cli.integration.targets import (
        should_use_legacy_skill_paths,
        user_scope_link_policy,
    )

    ctx.with_resource(user_scope_link_policy(global_))
    from ..core.remediation import bind_remedy_scope

    bind_remedy_scope(user_scope=global_)  # every remedy in this scope's form (#7365)
    manifest_path, refused = (None, None) if global_ else _project_manifest()
    if ctx.meta.get(FORMAT_META, "text").lower() == "json":
        from ._update_json import run_update_json

        run_update_json(
            run=_run_dep_update,
            project_manifest=manifest_path,
            global_=global_,
            check_only=check_only,
            options={
                "packages": packages,
                "assume_yes": assume_yes,
                "dry_run": dry_run,
                "verbose": verbose,
                "force": force,
                "parallel_downloads": parallel_downloads,
                "target": target,
                "legacy_skill_paths": legacy_skill_paths or should_use_legacy_skill_paths(),
                "trust_transitive_mcp": trust_transitive_mcp,
            },
        )
        return
    if global_:
        # User scope: operate on $APM_HOME/apm.yml. The cwd manifest walk and
        # the self-update back-compat shim apply only to project scope.
        scope = InstallScope.USER
        manifest_path = get_manifest_path(scope)
        if not manifest_path.is_file():
            _rich_error(
                f"No apm.yml found in {manifest_path.parent}. {USER_MANIFEST_MISSING.sentence()}"
            )
            sys.exit(1)
        if check_only:
            _rich_warning(
                "--check applies only to the self-update shim and is ignored with --global.",
                symbol="warning",
            )
        project_root = manifest_path.parent
    else:
        scope = InstallScope.PROJECT
        if manifest_path is None and refused is not None:
            # A stray manifest at or above $HOME is not a project (#5448): no
            # self-update forward either.
            refuse_home_manifest(refused, "update")
        if manifest_path is None:
            # Back-compat shim (one-release): when run outside a project,
            # forward to the renamed self-updater so existing users keep
            # working while we publicise ``apm self-update``.  Removed in
            # the release after this one.
            from apm_cli.commands.self_update import self_update as _self_update_cmd

            if target is not None:
                _rich_warning(
                    "--target is ignored when forwarding to 'apm self-update' "
                    f"(no apm.yml found). {CLI_BINARY_OUTDATED.sentence()}",
                    symbol="warning",
                )
            _rich_warning(deprecation_message("update-self-updater"), symbol="warning")
            ctx.invoke(_self_update_cmd, check=check_only)
            return

        if check_only:
            from apm_cli.commands.self_update import self_update as _self_update_cmd

            if target is not None:
                _rich_warning(
                    "--target is ignored when forwarding to 'apm self-update --check'. "
                    "Use 'apm update --dry-run' to preview dependency changes.",
                    symbol="warning",
                )
            _rich_warning(deprecation_message("update-check"), symbol="warning")
            ctx.invoke(_self_update_cmd, check=True)
            return

        project_root = manifest_path.parent
        if project_root != Path.cwd().resolve():
            _rich_info(
                f"Using apm.yml at {manifest_path} (project root: {project_root})",
                symbol="info",
            )

    from apm_cli.marketplace.catalog_policy import declare_catalog_policy

    # Catalog reads judge marketplace.allow at this project's root (G-MARKETPLACE-DENY-FETCH).
    declare_catalog_policy(project_root, no_policy=False)
    _run_dep_update(
        assume_yes=assume_yes,
        dry_run=dry_run,
        verbose=verbose,
        project_root=project_root,
        target=target,
        scope=scope,
        packages=packages,
        force=force,
        parallel_downloads=parallel_downloads,
        legacy_skill_paths=legacy_skill_paths or should_use_legacy_skill_paths(),
        trust_transitive_mcp=trust_transitive_mcp,
    )


@lockfile_writer(LockfileWriter.UPDATE)
def _run_dep_update(
    *,
    assume_yes: bool,
    dry_run: bool,
    verbose: bool,
    project_root: Path | None = None,
    target: str | list[str] | None = None,
    scope=None,
    packages: tuple[str, ...] = (),
    force: bool = False,
    parallel_downloads: int = 4,
    legacy_skill_paths: bool = False,
    trust_transitive_mcp: bool = False,
) -> None:
    """Serialize update with every other mutation of the same workspace."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile_generator import require_current_cli
    from apm_cli.install.manifest_journal import journaled_command
    from apm_cli.install.service import InstallService

    effective_scope = scope or InstallScope.PROJECT
    require_current_cli(project_root or Path.cwd(), command="apm update")
    # A killed migrating update's replay advice repeats this exact command (#5676).
    scope_options = ["--global"] if effective_scope is InstallScope.USER else []
    with (
        InstallService.catalog_freshness(update_refs=True, refresh=False),
        journaled_command("update", packages, scope_options),
    ):
        _run_dep_update_locked(
            assume_yes=assume_yes,
            dry_run=dry_run,
            verbose=verbose,
            project_root=project_root,
            target=target,
            scope=effective_scope,
            packages=packages,
            force=force,
            parallel_downloads=parallel_downloads,
            legacy_skill_paths=legacy_skill_paths,
            trust_transitive_mcp=trust_transitive_mcp,
        )


def _handle_unchanged_plan_no_op(
    retained_count: int,
    apm_package: Any,
    scope: Any,
    logger: Any,
    dry_run: bool,
    verified_sources: Any = None,
) -> bool:
    if retained_count:
        noun = "pin" if retained_count == 1 else "pins"
        logger.info(
            f"No dependencies updated; retained {retained_count} revision "
            f"{noun} at the current SHA."
        )
    else:
        _rich_success(
            "All dependencies already at their latest matching refs.",
            symbol="check",
        )
    _enforce_policy_without_changes(apm_package, scope, logger, dry_run, verified_sources)
    return False


def _stage_subdir_migrations(
    existing_lock,
    declared: list,
    only_packages,
    logger,
    *,
    marketplaces=None,
    pinned_keys=frozenset(),
    provenance: dict | None = None,
) -> list:
    """Plan and stage the v0.39.2 root-to-subdir migrations of this update (#5669).

    A full update migrates every eligible row. A named update (QL R155)
    migrates only the named rows, selecting the migrated key in their place,
    and names each other stale root once. A row whose revision pin moves in
    this update is named and left for the next one: no ref change and
    identity change in one step (G2). The catalog is read under the root
    ``marketplaces:`` binding, as re-verification does; the migrated key
    keeps the row's marketplace provenance in *provenance*.
    """
    from apm_cli.marketplace import subdir_migration
    from apm_cli.marketplace.catalog_origin import locked_provenance
    from apm_cli.marketplace.client import catalog_cache_writes_on_success
    from apm_cli.marketplace.project_marketplaces import bind_project_marketplaces

    try:
        with (
            bind_project_marketplaces(marketplaces),
            catalog_cache_writes_on_success(commit=False),
        ):
            planned = subdir_migration.plan_subdir_migrations(
                existing_lock,
                declared,
                warn=logger.warning,
                selected=lambda key: not only_packages or key in only_packages,
            )
    except subdir_migration.SubdirMigrationError as exc:  # refused before any write
        _rich_error(str(exc), symbol="error")
        sys.exit(1)
    selected = [
        m
        for m in planned
        if m.old_key not in pinned_keys and (not only_packages or m.old_key in only_packages)
    ]
    for migration in planned:
        if migration not in selected:
            logger.warning(migration.notice())
    for migration in selected:
        if only_packages:
            only_packages[only_packages.index(migration.old_key)] = migration.new_key
        row = existing_lock.dependencies.get(migration.old_key)
        if provenance is not None and row is not None:
            provenance[migration.new_key] = locked_provenance(row)
    subdir_migration.stage(declared, selected)
    return selected


def _announce_subdir_migrations(logger, migrations: list) -> None:
    """One named line per staged migration, old -> new, before consent."""
    for migration in migrations:
        logger.info(migration.summary())


def _write_subdir_migrations(migrations: list, backup: list) -> None:
    """Persist staged migrations in apm.yml once, after consent; exit before any lock write.

    *backup* receives the original text, the lock bytes, then each migration, so a later
    failure restores apm.yml unless the lock already committed a migrated key
    (:func:`_manifest_restored_on_failure`, G6 and C1).
    """
    if not migrations:
        return
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.marketplace.subdir_migration import (
        lock_bytes,
        read_manifest_text,
        rewrite_manifest,
    )

    path = manifest_file(Path("."))
    try:
        backup.append(read_manifest_text(path))
        backup.append(lock_bytes(get_lockfile_path(path.parent)))
        rewrite_manifest(path, migrations)
    except Exception as e:
        backup.clear()
        from apm_cli.core.remediation import MARKETPLACE_ROOT_SWITCH

        entries = ", ".join(f"{m.old_key} ({m.plugin}@{m.marketplace})" for m in migrations)
        switches = " ".join(
            MARKETPLACE_ROOT_SWITCH.bind(plugin=f"{m.plugin}@{m.marketplace}").sentence()
            for m in migrations
        )
        _rich_error(
            f"apm.yml was not migrated to the catalog's subdirectory for {entries}: {e} {switches}",
            symbol="error",
        )
        sys.exit(1)
    backup.extend(migrations)
    from apm_cli.models.apm_package import clear_apm_yml_cache

    clear_apm_yml_cache()
    migrations.clear()


@contextlib.contextmanager
def _manifest_restored_on_failure(backup: list, staged: tuple = ()):
    """Put apm.yml back when the update fails after a migration wrote it (#5669 G6).

    Disarmed once the lock holds a migrated key: past the lock commit (MCP/LSP
    reconcile, cleanup, scripts) apm.yml keeps the new key the lock names (C1).
    Each *staged* migration the failure undid is named once with its remedy,
    whether apm.yml was already written or the update failed before consent.
    """
    try:
        yield
    except BaseException as exc:
        if isinstance(exc, SystemExit) and not exc.code:
            raise
        restored = True
        if backup:
            from apm_cli.deps.lockfile import get_lockfile_path
            from apm_cli.marketplace.subdir_migration import restore_manifest
            from apm_cli.models.apm_package import clear_apm_yml_cache

            path = manifest_file(Path("."))
            restored = restore_manifest(
                path,
                backup[0],
                lock_path=get_lockfile_path(path.parent),
                lock_before=backup[1],
                new_keys=[migration.new_key for migration in backup[2:]],
            )
            clear_apm_yml_cache()
        for migration in staged if restored else ():
            _rich_error(migration.restored_line(), symbol="error")
        raise


def _refuse_manifest_then_reconcile_hooks(
    apm_package, scope, *, logger, dry_run: bool, target=None
) -> None:
    """Refuse a manifest update cannot honour, then reconcile bundle hooks.

    The refusal runs before any hook, script or lock write (#5455); either
    failure prints one [x] line and exits 1. ``--target`` (*target*) is judged as
    install judges it: naming only disabled experimental targets prints the
    enable hints and exits 0 with nothing written (#6328, #6608).
    """
    from apm_cli.install.local_bundle_hook_trust import (
        BundleHookRetirementIncomplete,
        reconcile_scope_bundle_hooks,
    )

    try:
        reject_manifest_before_write(
            apm_package,
            logger,
            cli_target=None if dry_run else target,
            create_config=not dry_run,
            preview=dry_run,
            scope=scope,
        )
        reconcile_scope_bundle_hooks(scope, apm_package, logger=logger, dry_run=dry_run)
    except (BundleHookRetirementIncomplete, DirectDependencyError) as e:
        logger.error(str(e))  # one [x] line naming what was kept, as install and prune
        sys.exit(1)


def _decline_plan() -> None:
    """A declined update applies nothing, not even the .gitattributes block (#6485)."""
    from apm_cli.install.helpers.gitattributes import note_cancelled

    note_cancelled()
    _rich_info("No changes applied.", symbol="info")


def _observe_plan(plan_state, revision_pin_updates) -> None:
    """Hand the plan state to a JSON-mode observer, when one is active."""
    observer = active_observer()
    if observer is not None:
        observer.state = plan_state
        observer.revision_pin_updates = tuple(revision_pin_updates)


def _refuse_unconfirmed() -> None:
    """Exit 1 where consent cannot be asked: JSON output or a non-interactive shell."""
    observer = active_observer()
    if observer is None and _stdin_is_tty():
        return
    message = (
        "Cannot prompt for confirmation in non-interactive shell. "
        "Re-run with --yes to apply, or --dry-run to preview."
    )
    if observer is not None:
        message = "JSON output never prompts. Re-run with --yes to apply."
        observer.refusal = (CONSENT_REQUIRED, message)
    _rich_error(message)
    sys.exit(1)


def _run_dep_update_locked(
    *,
    assume_yes: bool,
    dry_run: bool,
    verbose: bool,
    project_root: Path | None = None,
    target: str | list[str] | None = None,
    scope=None,
    packages: tuple[str, ...] = (),
    force: bool = False,
    parallel_downloads: int = 4,
    legacy_skill_paths: bool = False,
    trust_transitive_mcp: bool = False,
) -> None:
    """Core ``apm update`` flow: resolve, plan, prompt, install.

    When ``project_root`` is provided, the working directory is
    switched to it before running so install pipeline paths
    (``apm.yml``, ``apm.lock.yaml``, deployed primitives) resolve
    against the discovered project root, not the caller's cwd.

    ``scope`` selects project vs user deployment (defaults to project).
    ``packages`` narrows the refresh to the named dependencies; ``force``,
    ``parallel_downloads`` and ``legacy_skill_paths`` mirror the
    install-pipeline flags.
    """
    import os

    if project_root is not None and project_root != Path.cwd().resolve():
        os.chdir(project_root)

    # Surface the new semantics to CI users on every invocation: the
    # interactive prompt aborts non-TTY runs anyway, but a banner up
    # front prevents "why did our pipeline break overnight?" tickets
    # from teams whose CI calls 'apm update' assuming it self-updates
    # the CLI binary.
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        _rich_info(
            f"{UPDATE_REFRESHES_DEPENDENCIES} {CLI_BINARY_OUTDATED.sentence()}",
            symbol="info",
        )

    try:
        from apm_cli.commands.install import _install_apm_dependencies  # local import: heavy module
        from apm_cli.core.scope import InstallScope
        from apm_cli.models.apm_package import APMPackage
    except ImportError as e:  # pragma: no cover -- defensive
        _rich_error(f"APM dependency system not available: {e}")
        sys.exit(1)

    if scope is None:
        scope = InstallScope.PROJECT

    logger = InstallLogger(
        verbose=verbose, dry_run=dry_run, partial=bool(packages), command="update"
    )
    # Refuse <VAR> (#6297), then recover what a killed install or migrating update left
    # before apm.yml is read: planning sees the restored root, never the migrated entry (#5676).
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.removed_placeholders import prepare_install_entry

    try:
        prepare_install_entry(scope, dry_run=dry_run, logger=logger)
    except InstallFailureAlreadyRendered:
        sys.exit(1)

    try:
        apm_package = APMPackage.from_apm_yml(manifest_file(Path(".")))
    except (FileNotFoundError, ValueError) as e:
        _rich_error(f"Failed to parse apm.yml: {e}")
        sys.exit(1)
    from ..models.dependency.replacement import project_manifest_dependencies

    # Map any positional [PACKAGES] to canonical dependency keys for the
    # engine's only_packages filter; None means "refresh everything". A named
    # package must be declared even when apm.yml declares no APM dependencies
    # (#4263), so this runs before any reconcile or service-only path.
    only_packages = _resolve_only_packages(packages, project_manifest_dependencies(apm_package))
    _refuse_manifest_then_reconcile_hooks(
        apm_package, scope, logger=logger, dry_run=dry_run, target=target
    )
    if _handle_service_only_update(
        apm_package=apm_package,
        scope=scope,
        target=target,
        dry_run=dry_run,
        logger=logger,
        verbose=verbose,
        force=force,
        trust_transitive_mcp=trust_transitive_mcp,
    ):
        return

    # Stage revision-pin rewrites on an owned package copy. The install
    # pipeline must resolve against the new SHAs, but declined/dry-run paths
    # should not mutate the APMPackage instance parsed from the on-disk manifest.
    staged_apm_package = copy.deepcopy(apm_package)
    all_declared_deps = project_manifest_dependencies(staged_apm_package)

    revision_pin_resolution = _resolve_and_stage_revision_pin_updates(
        all_declared_deps=all_declared_deps,
        only_packages=only_packages,
        logger=logger,
        max_workers=parallel_downloads if parallel_downloads > 0 else 1,
    )
    revision_pin_updates = revision_pin_resolution.updates

    plan_state = _UpdateRunState()
    _observe_plan(plan_state, revision_pin_updates)
    # v0.39.2 root rows of legacy marketplace subdir entries, staged after the
    # lock is re-verified below; written to apm.yml only at the consent gate (#5669).
    subdir_migrations: list = []
    manifest_backup: list = []  # apm.yml before the migration write, for rollback

    def _apply_revision_pin_manifest_updates() -> None:
        """Persist staged revision-pin updates exactly once after consent."""
        _write_subdir_migrations(subdir_migrations, manifest_backup)
        if not revision_pin_updates or plan_state.revision_pins_applied:
            return
        try:
            apply_revision_pin_updates(manifest_file(Path(".")), revision_pin_updates)
        except Exception as e:
            _rich_error(f"Failed to update apm.yml revision pins: {e}")
            sys.exit(1)
        from apm_cli.models.apm_package import clear_apm_yml_cache

        clear_apm_yml_cache()
        plan_state.revision_pins_applied = True

    from apm_cli.core.lifecycle_scripts import DeferredPreInstall, deferring_pre_install

    pre_install_gate = DeferredPreInstall()
    _fire_pre_update = functools.partial(
        _fire_pre_update_once,
        plan_state,
        pre_install_gate,
        apm_package=staged_apm_package,
        scope=scope,
        logger=logger,
        verbose=verbose,
        # A preview executes nothing.
        enabled=bool(all_declared_deps) and not dry_run,
    )

    def _confirm_plan_application() -> bool:
        """Run the single update consent gate."""
        if assume_yes:
            _fire_pre_update()
            _apply_revision_pin_manifest_updates()
            plan_state.proceeded = True
            return True

        _refuse_unconfirmed()

        proceed = interactive.confirm("Apply these changes?", default=False, show_default=True)
        plan_state.proceeded = proceed
        if not proceed:
            _decline_plan()
            return False
        _fire_pre_update()
        _apply_revision_pin_manifest_updates()
        return True

    def _plan_callback(plan: UpdatePlan) -> bool:
        """Render plan, prompt, and decide whether to proceed."""
        plan_state.plan = plan
        _announce_subdir_migrations(logger, subdir_migrations)

        revision_plan = render_revision_pin_update_plan(
            revision_pin_updates, primitive_change_details(plan)
        )
        if revision_plan:
            _rich_echo(revision_plan)
            _rich_echo("")

        # A moved revision pin is already listed above; list each package once (#4208).
        unpinned_plan = plan.excluding(update.dep_key for update in revision_pin_updates)
        from apm_cli.marketplace.version_pins import (
            has_pending_pin_repairs,
            staged_ref_pin_repair_details,
        )

        pin_repairs = staged_ref_pin_repair_details()
        plan_state.pin_repairs = pin_repairs
        has_pin_repairs = bool(pin_repairs) or has_pending_pin_repairs()
        if unpinned_plan.has_changes:
            rendered = render_plan_text(unpinned_plan, verbose=verbose)
            if rendered:
                _rich_echo(rendered)
                _rich_echo("")
        elif not revision_pin_updates:
            plan_state.gate_retirement = not _exec_reconcile_required and (
                _gate_retirements_pending(_existing_lock, _modules_dir, scope, staged_apm_package)
            )
            reconcile_note = _reconcile_note(_exec_reconcile_required, plan_state.gate_retirement)
            if reconcile_note:
                logger.info(reconcile_note)
            elif (
                not _cache_rehydration_required
                and not _restored_provenance
                and not has_pin_repairs
                # A resolved skills:/targets: selection the lock does not record:
                # install would redeploy and record it, so update does too (#7507).
                and not plan.selection_changes
            ):
                # No changes to apply: pre-update runs as it always has.
                _fire_pre_update()
                return _handle_unchanged_plan_no_op(
                    len(revision_pin_resolution.skips),
                    apm_package,
                    scope,
                    logger,
                    dry_run,
                    plan.verified_sources,
                )
            if not has_pin_repairs:
                plan_state.cache_rehydration_requested, plan_state.cache_restore_required = (
                    True,
                    _cache_rehydration_required
                    and _selected_copies_need_restore(
                        _existing_lock,
                        only_packages,
                        plan.selected_keys,
                        _missing_keys,
                        _contradicting_keys,
                    ),
                )

        rendered_pin_repairs = _render_pin_repairs_plan(pin_repairs)
        if rendered_pin_repairs:
            _rich_echo(rendered_pin_repairs)
            _rich_echo("")

        if revision_pin_updates and unpinned_plan.has_changes:
            pin_count = len(revision_pin_updates)
            dep_count = len(unpinned_plan.changed_entries)
            pin_noun = "pin rewrite" if pin_count == 1 else "pin rewrites"
            dep_noun = "dependency change" if dep_count == 1 else "dependency changes"
            logger.info(f"Total: {pin_count} revision {pin_noun} + {dep_count} {dep_noun}.")
            _rich_echo("")

        if dry_run:
            _rich_info(
                "Dry run: no changes applied. Re-run without --dry-run to update.",
                symbol="info",
            )
            return False

        if plan_state.cache_rehydration_requested:
            # Unchanged refs need no consent; restoring copies is not a dependency change.
            _fire_pre_update()
            plan_state.proceeded = True
            return True

        return _confirm_plan_application()

    # Snapshot the pre-update lockfile's MCP/LSP state before
    # ``_install_apm_dependencies`` regenerates it. The lockfile phase
    # carries ``mcp_servers``/``mcp_configs`` forward unreconciled (see
    # ``install/phases/lockfile.py::_preserve_existing_mcp_state``), so this
    # is the correct "old" baseline for stale-server detection below. LSP
    # fields have no such carry-forward, so they must be captured here too.
    from apm_cli.core.scope import get_apm_dir, get_deploy_root, get_modules_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    _apm_dir = get_apm_dir(scope)
    _modules_dir = get_modules_dir(scope)
    _mcp_lsp_project_root = get_deploy_root(scope)
    _lock_path = get_lockfile_path(_apm_dir)
    _marketplaces = (
        None if scope is InstallScope.USER else getattr(apm_package, "marketplaces", None)
    )
    _existing_lock, _restored_provenance = _reverified_lock(
        LockFile.read(_lock_path),
        _lock_path,
        logger,
        dry_run=dry_run,
        marketplaces=_marketplaces,
    )
    subdir_migrations.extend(
        _stage_subdir_migrations(
            _existing_lock,
            all_declared_deps,
            only_packages,
            logger,
            marketplaces=_marketplaces,
            pinned_keys={update.dep_key for update in revision_pin_updates},
            provenance=_restored_provenance,
        )
    )
    # A named update retires the migrated root in the same lock write (R173 F5).
    _staged_migrations = tuple(subdir_migrations)
    _retired_roots = frozenset(migration.old_key for migration in _staged_migrations)
    # Found before install: its resolve phase restores copies before the plan callback.
    _contradicting_keys = _locked_copy_contradicts_lock(_existing_lock, _modules_dir)
    _missing_keys = (
        _missing_copy_keys(_existing_lock, _modules_dir) if only_packages else frozenset()
    )
    _cache_rehydration_required = _module_cache_needs_rehydration(
        _existing_lock,
        _modules_dir,
    ) or bool(_contradicting_keys)
    _exec_reconcile_required = not _cache_rehydration_required and _executables_need_reconcile(
        _existing_lock, _modules_dir, scope, apm_package
    )

    with _manifest_restored_on_failure(manifest_backup, _staged_migrations):
        try:
            # pre-update, then pre-install, fire at the consent gate in
            # _plan_callback, never before it (#6410, #6425).
            with deferring_pre_install(pre_install_gate):
                result = _install_apm_dependencies(
                    staged_apm_package,
                    update_refs=True,
                    verbose=verbose,
                    scope=scope,
                    only_packages=only_packages,
                    force=force,
                    parallel_downloads=parallel_downloads,
                    logger=logger,
                    plan_callback=_plan_callback,
                    marketplace_provenance=_restored_provenance or None,
                    retired_dep_keys=_retired_roots,
                    target=target,
                    legacy_skill_paths=legacy_skill_paths,
                    lsp_preflight=LspPreflight(),
                    trust_transitive_mcp=trust_transitive_mcp,
                    post_install_after_services=True,
                    preview_plan=dry_run,
                )
                # Nothing reached the plan gate (nothing to resolve): no change
                # was proposed, so the pre scripts run as they always have.
                _fire_pre_update(unplanned_only=True)
        except FrozenInstallError as e:
            _rich_error(str(e))
            for reason in e.reasons:
                logger.error_detail(reason)
            logger.error_tip("Tip: run 'apm outdated' to see what changed, then 'apm update'.")
            sys.exit(1)
        except AuthenticationError as e:
            _rich_error(str(e))
            if e.diagnostic_context:
                logger.error_detail(e.diagnostic_context)
            logger.error_tip("Tip: run 'apm doctor' to diagnose auth and connectivity.")
            sys.exit(1)
        except PolicyViolationError as e:
            logger.render_summary()
            _rich_error(f"{e} Nothing was written.", symbol="error", err=True)
            sys.exit(1)
        except (DirectDependencyError, RequiredIntegrationError) as e:
            logger.error(str(e))
            sys.exit(1)
        except click.UsageError:
            raise
        except Exception as e:
            _rich_error(f"Error updating dependencies: {e}")
            if not verbose:
                _rich_info("Run with --verbose for detailed diagnostics.")
            sys.exit(1)

        from apm_cli.install.summary import exit_unless_install_result_allows_success

        exit_unless_install_result_allows_success(
            logger=logger,
            result=result,
            allow_neutral_outcome=True,
        )

    plan = plan_state.plan
    if plan is None or not isinstance(plan, UpdatePlan):
        _fire_post_hooks_for_unplanned_noop(
            plan_state,
            result=result,
            apm_package=staged_apm_package,
            scope=scope,
            logger=logger,
            verbose=verbose,
            enabled=bool(all_declared_deps) and not dry_run,
        )
        return

    target_decision = getattr(result, "target_decision", None)
    # A declined pin repair is a refusal, never a no-op that may still write.
    reconcile_noop = (
        not dry_run
        and not plan.has_changes
        and not revision_pin_updates
        and not plan_state.pin_repairs
    )
    if plan_state.proceeded or reconcile_noop:
        from apm_cli.install.manifest_reconcile import reconcile_project_deployed_state
        from apm_cli.utils.diagnostics import DiagnosticCollector

        reconciled = DiagnosticCollector(verbose=verbose)
        reconcile_project_deployed_state(
            Path.cwd(),
            explicit_target=target_decision.value if target_decision else target,
            deploy_root=_mcp_lsp_project_root,
            lock_root=_apm_dir,
            user_scope=scope is InstallScope.USER,
            diagnostics=reconciled,
        )
        reconciled.render_summary()

    if plan_state.proceeded:
        if revision_pin_updates:
            try:
                _annotate_lockfile_revision_tags(Path.cwd(), revision_pin_updates)
            except Exception as e:
                _rich_error(f"Failed to record revision-pin tags in apm.lock.yaml: {e}")
                sys.exit(1)

    if plan_state.proceeded or reconcile_noop:
        try:
            _run_mcp_lsp_integration(
                scope=scope,
                project_root=_mcp_lsp_project_root,
                existing_lock=_existing_lock,
                lock_path=_lock_path,
                target_decision=target_decision,
                diagnostics=getattr(result, "diagnostics", None),
                logger=logger,
                verbose=verbose,
                executable_context=(
                    getattr(result, "exec_allow_map", None),
                    getattr(result, "exec_allow_resolved", False),
                ),
                force=force,
                trust_transitive_mcp=trust_transitive_mcp,
                native_route=_pipeline_native_route(result, target_decision, target),
            )
        except RequiredIntegrationError as e:
            logger.error(str(e))
            logger.render_summary()
            sys.exit(1)
        except Exception as e:
            logger.error(f"Error reconciling MCP/LSP servers: {e}")
            logger.render_summary()
            if not verbose:
                logger.info("Run with --verbose for detailed diagnostics.")
            sys.exit(1)

    _fire_post_install_hook(
        plan_state,
        result=result,
        apm_package=staged_apm_package,
        scope=scope,
        logger=logger,
        verbose=verbose,
        enabled=bool(all_declared_deps) and not dry_run,
    )

    if plan_state.proceeded:
        # Name files cleanup kept (#3701) and other install warnings once.
        update_diagnostics = getattr(result, "diagnostics", None)
        if update_diagnostics is not None and update_diagnostics.has_diagnostics:
            update_diagnostics.render_summary()
        # Report the number of dependencies that actually changed (per the
        # plan), not the total tree re-materialized (result.installed_count).
        # The latter counts unchanged deps that were re-integrated, which
        # contradicts the "N updated" line the plan just printed.
        # A removal-only plan does not materialize packages. Check the final
        # lock for deletions because cleanup can retain edited deployments.
        installed = getattr(result, "installed_count", 0)
        changed = len(plan.changed_entries)
        _render_update_completion_summary(
            installed=installed,
            changed=changed,
            removed=_count_removal_only_changes(plan, _lock_path, installed),
            revision_pin_updates=revision_pin_updates,
            plan_state=plan_state,
            exec_reconcile_required=_exec_reconcile_required,
            restored_provenance=bool(_restored_provenance),
            logger=logger,
        )

    _fire_post_update_hook(
        plan_state,
        apm_package=staged_apm_package,
        scope=scope,
        logger=logger,
        verbose=verbose,
        enabled=bool(all_declared_deps) and not dry_run,
    )


def _fire_post_hooks_for_unplanned_noop(
    state: _UpdateRunState,
    *,
    result: Any,
    apm_package: Any,
    scope: Any,
    logger: CommandLogger | None,
    verbose: bool,
    enabled: bool,
) -> None:
    """Pair ``post-install`` and ``post-update`` when ``plan_callback`` never ran (#7043)."""
    _fire_post_install_hook(
        state,
        result=result,
        apm_package=apm_package,
        scope=scope,
        logger=logger,
        verbose=verbose,
        enabled=enabled,
    )
    _fire_post_update_hook(
        state,
        apm_package=apm_package,
        scope=scope,
        logger=logger,
        verbose=verbose,
        enabled=enabled,
    )


def _fire_post_install_hook(
    state: _UpdateRunState,
    *,
    result: Any,
    apm_package: Any,
    scope: Any,
    logger: CommandLogger | None,
    verbose: bool,
    enabled: bool,
) -> None:
    """Run ``result.post_install`` (which also carries the withheld lockfile verdict)
    whenever set, and gate only hook firing on ``enabled`` (#7043)."""
    post_install = getattr(result, "post_install", None)
    if post_install is not None:
        post_install()
        return
    if not enabled:
        return
    if state.pre_update_fired:
        _fire_update_scripts(
            "post-install",
            apm_package=apm_package,
            scope=scope,
            logger=logger,
            verbose=verbose,
            enabled=enabled,
        )


def _fire_post_update_hook(
    state: _UpdateRunState,
    *,
    apm_package: Any,
    scope: Any,
    logger: CommandLogger | None,
    verbose: bool,
    enabled: bool,
) -> None:
    """Pair ``post-update`` with an update that ran pre-hooks (#7043)."""
    if not enabled:
        return
    if state.proceeded or state.pre_update_fired:
        _fire_update_scripts(
            "post-update",
            apm_package=apm_package,
            scope=scope,
            logger=logger,
            verbose=verbose,
            enabled=enabled,
        )


def _fire_pre_update_once(
    state: _UpdateRunState,
    pre_install: Any,
    *,
    unplanned_only: bool = False,
    **script_options: Any,
) -> None:
    """Run ``pre-update`` then the held ``pre-install`` once the update may apply.

    The consent gate calls this after approval, and a run with no change to
    apply calls it as before; a run refused or declined at the gate never does
    (#6410, #6425). ``pre_install`` is the update's ``DeferredPreInstall``.
    ``unplanned_only`` fires only when the plan gate was never reached.
    """
    if (
        not script_options.get("enabled", True)
        or state.pre_update_fired
        or (unplanned_only and state.plan is not None)
    ):
        return
    state.pre_update_fired = True
    _fire_update_scripts("pre-update", **script_options)
    pre_install.fire()


def _fire_update_scripts(
    event_name: str,
    *,
    apm_package: Any,
    scope: Any,
    logger: CommandLogger | None,
    verbose: bool,
    enabled: bool = True,
) -> None:
    """Build a script runner and fire an update lifecycle event.

    Best-effort: all exceptions are swallowed so scripts never block
    the update flow.
    """
    # Empty manifests historically skip update scripts, including on preview.
    if not enabled:
        return

    import contextlib

    with contextlib.suppress(Exception):
        from apm_cli.core.lifecycle_scripts import (
            build_runner_from_context,
            event_for_dependencies,
        )

        project_root = None
        pkg_path = getattr(apm_package, "package_path", None)
        if pkg_path is not None:
            project_root = str(pkg_path)

        runner = build_runner_from_context(
            logger=logger,
            verbose=verbose,
            project_root=project_root,
        )

        event = event_for_dependencies(
            event_name,
            apm_package.get_apm_dependencies(),
            scope=scope.value if hasattr(scope, "value") else str(scope),
            working_directory=project_root,
        )

        runner.fire(event_name, event)


__all__ = ["update"]
