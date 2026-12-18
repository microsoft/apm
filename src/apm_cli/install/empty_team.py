"""apm.yml ``targets: []``: the team commits no harness files (OpenAPM req-mf-030)."""

from __future__ import annotations

from pathlib import Path

from apm_cli.core.scope import InstallScope

EMPTY_TEAM_TARGETS = "none, the team commits no harness files"


class HookRetirementError(RuntimeError):
    """The empty team's migration could not disable a merge hook; nothing was deleted."""


def declared(ctx) -> bool:
    """Whether this project install's apm.yml declares ``targets: []``.

    Read from the manifest as well as the target decision, so a ``--target`` flag
    (which only selects the developer's own harness) never hides the empty team.
    """
    from apm_cli.core.target_detection import declares_empty_team

    decision = getattr(ctx, "target_decision", None)
    if decision is not None and declares_empty_team(decision):
        return True
    if getattr(ctx, "scope", None) not in (None, InstallScope.PROJECT):
        return False
    declaration = getattr(getattr(ctx, "apm_package", None), "target_declaration", None)
    return declaration is not None and declaration.empty_team


def removal_migrates(project_root: Path, requested: list[str], unchanged: list[str]) -> bool:
    """Whether a removal that leaves ``targets: []`` migrates the lock (req-mf-030 (d)).

    Decided from canonical names, never argument counts: the removal took a harness
    out of apm.yml, or it names a harness the lockfile recorded as a team harness
    (apm.yml was hand-edited to ``[]``). Naming any other harness is a no-op.
    """
    if any(name not in unchanged for name in requested):
        return True
    from apm_cli.deps.lockfile import LockFile, LockfileFormatError, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(project_root))
    except (LockfileFormatError, OSError):  # named by the next command that reads it
        return False
    recorded = set(getattr(lock, "manifest_targets", None) or ())
    return any(name in recorded for name in requested)


_PRESERVED = "empty-team-preserved"


def protect_preserved(ctx) -> None:
    """Mark read-only, for this install's writers, every file a prior team record names.

    req-mf-030 (c): with ``targets: []`` a prior record is preserved unchanged, and a
    preserved file is changed only by the migration or by removing its dependency, so
    no deploy, ``--force`` or not, in git or out, rewrites or recreates it.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    lock = getattr(ctx, "existing_lockfile", None)
    memo = invocation_memo(_PRESERVED)
    if memo is None or lock is None or not declared(ctx):
        return
    paths = {
        path.replace("\\", "/").rstrip("/")
        for dependency in lock.dependencies.values()
        for path in dependency.deployed_files
    }
    memo["paths"] = paths
    memo["folders"] = {parent for path in paths for parent in _ancestors(path)}


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


def preserved_refusal(rel_path: str) -> str | None:
    """The one line for a write the empty team's preserved record keeps, else ``None``."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_PRESERVED)
    if not memo:
        return None
    key = rel_path.replace("\\", "/").rstrip("/")
    if key not in memo["paths"] and key not in memo["folders"]:
        return None
    from apm_cli.core.remediation import kept_note

    return kept_note(
        key,
        "apm.lock.yaml keeps it for the team (targets: []), so no install rewrites it",
        "Removing the last team target retires it.",
    )


def native_run_targets(ctx, names) -> list[str]:
    """The harnesses of this run that evaluate a team native plugin row.

    With an empty team every harness is the developer's own, so none does: a native
    row the prior lockfile holds is carried whole until the explicit migration
    (req-mf-030 (c)), and a new plugin deploys its skills loose (req-mf-030 (f)).
    """
    return [] if declared(ctx) else list(names)


def lock_only(project_root, target_decision, scope: InstallScope, logger) -> bool:
    """Whether a project install of an empty team only locks the dependency graph.

    Every harness is the developer's own. With none found (CI, a fresh clone), the
    install runs like ``apm lock``: it resolves and locks the dependencies, writes
    no harness file, and keeps every deployed file and record a prior lockfile
    holds (req-mf-030 (b), (c)), saying so in one line. A developer with a harness
    of their own gets the full install, deployed through the personal overlay
    (req-mf-030 (e)) beside an empty team set.
    """
    from apm_cli.core.target_detection import declares_empty_team, provenance_line
    from apm_cli.install.harness_overlay import personal_choice
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    if scope is not InstallScope.PROJECT or not declares_empty_team(target_decision):
        return False
    from apm_cli.install.overlay_choice import detects_personal

    try:  # CI routes no home harness, so the run only locks (J35: the selection's gate)
        harnesses = personal_choice(project_root).harnesses if detects_personal() else ()
    except OverlayStateUnreadable as error:  # named once by its owner; no personal harness
        name_unreadable(error)
        harnesses = ()
    if harnesses:
        return False
    line = provenance_line([EMPTY_TEAM_TARGETS], f"{target_decision.source} targets: []")
    if logger is not None:
        logger.announce_targets(line)
    else:
        from apm_cli.utils.console import _rich_info

        _rich_info(line, symbol="info")
    return True


def retire_team_outputs(
    project_root, diagnostics, logger
) -> tuple[list[str], list[str], list[str]]:
    """Migrate a lockfile to the empty team (req-mf-030 (d)); return ``(deleted, kept, hooks)``.

    *hooks* names each harness setting or hook ownership file whose APM hooks
    the migration disabled, so the command names every file it changed.

    Removing the last team harness is the explicit migration of the records a
    prior lockfile holds. Merge hooks APM wrote into harness settings are disabled
    first (their entries and sidecars are not deployed files); if that fails,
    ``HookRetirementError`` is raised before any file is deleted. A file goes only when the req-lk-024 deployment
    evidence (a local receipt or the locked render, never a lockfile hash alone)
    proves its bytes are the ones APM deployed; every other file stays and is
    named. A native plugin root and its harness settings retire through the
    native owner, which keeps and names a root whose bytes changed. Every
    deployed harness output record leaves the lockfile; MCP and LSP rows stay.
    The caller holds the lockfile writer scope.

    All or nothing: the lockfile's writability is checked before any change,
    and every hook setting, sidecar, deleted file and the lockfile itself are
    journaled at the write seam, so a failure at any step, the lockfile commit
    included, puts each of them back (the caller restores apm.yml).
    """
    from apm_cli.deps.lockfile import ensure_lockfile_writable, get_lockfile_path
    from apm_cli.install.transaction import journaled_apply

    path = get_lockfile_path(project_root)
    ensure_lockfile_writable(path)
    with journaled_apply(project_root, until_lockfile_commits=True) as journal:
        journal.record(path)
        return _retire_journaled(project_root, path, diagnostics, logger)


def _keeps_service_row(locator, service_targets) -> bool:
    """An MCP or LSP service row survives the migration; a harness file row never does.

    An older lock attributes a shared-root file (``.agents/skills/...``) to
    ``legacy``; that row is a file the migration removed, so it goes (FSjV6).
    """
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, LocatorKind

    if locator.target == UNATTRIBUTED_TARGET:
        return locator.kind is LocatorKind.URI
    return locator.target in service_targets


def _retire_journaled(
    project_root, path, diagnostics, logger
) -> tuple[list[str], list[str], list[str]]:
    """:func:`retire_team_outputs`' changes, made inside its journal."""
    from apm_cli.claude_plugins.registrar import native_ownership
    from apm_cli.core.deployment_state import DeploymentLedger, drop_deployed_harness_output
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import _NON_HARNESS_LEDGER_TARGETS
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_regular import read_lockfile_bytes
    from apm_cli.deps.lockfile_write_authority import persist_retired_lockfile
    from apm_cli.install.manifest_reconcile import reconcile_dropped_merge_hook_targets
    from apm_cli.install.overlay_pull_risk import cleanup_keeps, release_tracked_personal
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.native_plugins.uninstall import reconcile_after_uninstall

    hooks = reconcile_dropped_merge_hook_targets(project_root, [], [])
    if hooks.get("errors"):
        raise HookRetirementError(
            f"{hooks['errors']} merge hook setting(s) could not be disabled, so no team "
            "file was deleted and apm.lock.yaml is unchanged"
        )
    from apm_cli.utils.paths import portable_relpath

    hook_files = [
        portable_relpath(Path(changed), project_root)
        for changed in dict.fromkeys(hooks.get("changed_paths", ()))
    ]
    lock = LockFile.read(path)
    if lock is None:
        return [], [], hook_files
    ownership, lock_bytes = native_ownership(lock), read_lockfile_bytes(path)
    evidence = DeploymentEvidence.collect(
        project_root,
        user_scope=False,
        lockfile=lock,
        lockfile_root=project_root,
        diagnostics=diagnostics,
        kept=(),
    )
    targets = list(KNOWN_TARGETS.values())
    deleted: list[str] = []
    kept: list[str] = []
    for key, dependency in lock.dependencies.items():
        if not dependency.deployed_files:
            continue
        keep = cleanup_keeps(project_root, list(dependency.deployed_files))  # t5a owner
        result = remove_stale_deployed_files(
            [rel for rel in dependency.deployed_files if rel not in keep],
            project_root,
            dep_key=key,
            targets=targets,
            diagnostics=diagnostics,
            evidence=evidence,
            recorded_hashes=dict(dependency.deployed_file_hashes),
            failed_path_retained=False,
        )
        BaseIntegrator.cleanup_empty_parents(result.deleted_targets, project_root)
        deleted.extend(result.announced_paths)
        kept.extend(result.retained)
    drop_deployed_harness_output(lock)
    lock.deployment_ledger = DeploymentLedger(
        records={
            locator: record
            for locator, record in lock.deployment_ledger.records.items()
            if _keeps_service_row(record.locator, _NON_HARNESS_LEDGER_TARGETS)
        }
    )
    persist_retired_lockfile(lock, path)  # raises: the journal puts every file back
    release_tracked_personal(project_root)  # a personal claim on a tracked path drops (t5a)
    if ownership:
        reconcile_after_uninstall(
            deploy_root=project_root,
            modules_dir=(project_root / "apm_modules").absolute(),
            scope=InstallScope.PROJECT,
            lockfile=lock,
            logger=logger,
            ownership=ownership,
            lock_bytes=lock_bytes,
            lockfile_path=path,
        )
    return deleted, list(dict.fromkeys(kept)), hook_files
