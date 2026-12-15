"""apm.yml ``targets: []``: the team commits no harness files (OpenAPM req-mf-030)."""

from __future__ import annotations

from apm_cli.core.scope import InstallScope

EMPTY_TEAM_TARGETS = "none, the team commits no harness files"


def locks_graph_only(target_decision, scope: InstallScope, logger) -> bool:
    """Whether a project install of an empty team only locks the dependency graph.

    Every harness is the developer's own, so the install runs like ``apm lock``: it
    resolves and locks the dependencies, writes no harness file, and keeps every
    deployed file and record a prior lockfile holds (req-mf-030 (b), (c)). It says
    so in one line.
    """
    from apm_cli.core.target_detection import declares_empty_team, provenance_line

    if scope is not InstallScope.PROJECT or not declares_empty_team(target_decision):
        return False
    line = provenance_line([EMPTY_TEAM_TARGETS], f"{target_decision.source} targets: []")
    if logger is not None:
        logger.announce_targets(line)
    else:
        from apm_cli.utils.console import _rich_info

        _rich_info(line, symbol="info")
    return True


def retire_team_outputs(project_root, diagnostics) -> tuple[list[str], list[str]]:
    """Migrate a lockfile to the empty team (req-mf-030 (d)); return ``(deleted, kept)``.

    Removing the last team harness is the explicit migration of the records a
    prior lockfile holds. A file goes only when the req-lk-024 deployment
    evidence (a local receipt or the locked render, never a lockfile hash alone)
    proves its bytes are the ones APM deployed; every other file stays and is
    named. Every deployed harness output record leaves the lockfile; MCP and LSP
    rows stay. The caller holds the lockfile writer scope.
    """
    from apm_cli.core.deployment_state import DeploymentLedger
    from apm_cli.core.target_detection import _NON_HARNESS_LEDGER_TARGETS
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
    from apm_cli.integration.targets import KNOWN_TARGETS

    path = get_lockfile_path(project_root)
    lock = LockFile.read(path)
    if lock is None:
        return [], []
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
        dependency.deployed_files = []
        dependency.deployed_file_hashes = {}
    lock.local_deployed_files = []
    lock.local_deployed_file_hashes = {}
    lock.deployment_ledger = DeploymentLedger(
        records={
            locator: record
            for locator, record in lock.deployment_ledger.records.items()
            if record.locator.target in _NON_HARNESS_LEDGER_TARGETS
        }
    )
    lock.write(path)
    return deleted, list(dict.fromkeys(kept))
