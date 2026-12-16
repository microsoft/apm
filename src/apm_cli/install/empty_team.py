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

    if scope is not InstallScope.PROJECT or not declares_empty_team(target_decision):
        return False
    if personal_choice(project_root).harnesses:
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
    from apm_cli.install.manifest_reconcile import reconcile_dropped_merge_hook_targets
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
        result = remove_stale_deployed_files(
            list(dependency.deployed_files),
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
            if record.locator.target in _NON_HARNESS_LEDGER_TARGETS
        }
    )
    lock.write(path)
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
