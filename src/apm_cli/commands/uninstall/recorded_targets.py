"""Targets uninstall reconciles after apm.yml changes its targets (#4636)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any


def lock_recorded_targets(targets: list[Any], lockfile: Any) -> tuple[list[Any], list[str]]:
    """Split *targets* into the ones apm.lock.yaml holds deployments for and the new ones.

    Uninstall reconciles only targets the project was installed for, so every
    file it writes is recorded (I1). The evidence is the target each recorded
    deployment row names, never ``manifest_targets``: any changed lock write
    refreshes that from the current apm.yml. A legacy row on a root several
    targets share (``.agents/``) counts only for the one candidate governing
    it. A target apm.yml declares since then is left to ``apm install``.
    """
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, DeploymentLedgerCodec
    from apm_cli.install.target_governance import install_governance, is_governed_by_install

    if lockfile is None:
        return list(targets), []
    files = [
        record.locator
        for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values()
        if record.locator.runtime is None
    ]
    if not files:
        return list(targets), []
    named = {locator.target for locator in files}
    unattributed = [locator.value for locator in files if locator.target == UNATTRIBUTED_TARGET]
    governance = {target.name: install_governance([target]) for target in targets}

    def governing(path: str) -> list[str]:
        return [name for name, rule in governance.items() if is_governed_by_install(path, *rule)]

    exclusive = {names[0] for path in unattributed if len(names := governing(path)) == 1}
    kept = [target for target in targets if target.name in named | exclusive]
    kept_names = {target.name for target in kept}
    return kept, [target.name for target in targets if target.name not in kept_names]


def reconciled_targets(targets: list[Any], lockfile: Any, logger: Any) -> list[Any]:
    """Return the lock-recorded *targets*, naming once the ones left to ``apm install``."""
    from apm_cli.core.remediation import UNINSTALL_NEW_TARGET_UNDEPLOYED

    kept, new = lock_recorded_targets(targets, lockfile)
    if new:
        shown = ", ".join(new)
        logger.progress(
            f"Not deployed to {shown}: this project was not installed for it yet. "
            + UNINSTALL_NEW_TARGET_UNDEPLOYED.bind(targets=shown).sentence()
        )
    return kept


def uninstall_hook_targets(
    deploy_root: Path, manifest_path: Path, lockfile: Any, *, user_scope: bool
) -> list[Any]:
    """The targets whose merged hook configs uninstall cleans, as the engine resolves them."""
    from apm_cli.integration.skill_layout import resolve_reintegration_targets
    from apm_cli.models.apm_package import APMPackage

    try:
        declared = list(APMPackage.from_apm_yml(manifest_path).canonical_targets)
    except Exception:
        # An unparseable manifest skips integration cleanup entirely.
        return []
    targets = resolve_reintegration_targets(
        deploy_root, user_scope=user_scope, explicit_target=declared or None
    )
    return lock_recorded_targets(targets, lockfile)[0]


class _SurvivingRows:
    """The lockfile as uninstall leaves it: every row but the removed ones."""

    def __init__(self, lockfile: Any, removed_keys: Any) -> None:
        self._rows = [
            row
            for key, row in (lockfile.dependencies.items() if lockfile is not None else ())
            if key not in removed_keys
        ]

    def get_all_dependencies(self) -> list[Any]:
        return list(self._rows)


def stop_refused_uninstall(
    logger: Any, lines: list[str], remedy: str, *, cleanup: str = "managed hook"
) -> None:
    """Name each refusal, say nothing changed, give the remedy, exit 1 (R42, R94b, #5625)."""
    import sys

    for line in lines:
        logger.warning(line)
    logger.warning(
        f"Uninstall stopped: {cleanup} cleanup is incomplete; apm.yml, apm.lock.yaml "
        "and deployed files were not changed."
    )
    logger.progress(remedy)
    logger.error("Uninstall refused before any change.")
    sys.exit(1)


def scoped_uninstall_remedy(entry: Any, packages: str, *, user_scope: bool) -> str:
    """*entry*'s sentence for retrying this uninstall in its own scope (``-g`` kept)."""
    bound = entry.bind(packages=packages)
    if user_scope:
        bound = bound.with_command(f"apm uninstall -g {packages}")
    return bound.sentence()


def refuse_refused_hook_cleanup(
    deploy_root: Path, manifest_path: Path, lockfile: Any, removed_keys: Any, logger: Any, **scope
) -> None:
    """Exit 1 before any change when hook cleanup would refuse or keep a removed package's hooks.

    Uninstall would write apm.yml and drop lock rows before its hook sync met
    a linked config (#5593), and would leave behind a hook entry or file it
    cannot prove it wrote (R94b: edited, or unrecorded). Asked first, either
    refusal changes nothing, so the package keeps its declaration and lock row
    and a rerun retries; ``--dry-run`` reports the same refusal. *scope*
    carries ``user_scope`` and ``packages``.
    """
    from apm_cli.core.remediation import (
        UNINSTALL_HOOK_CONFIG_REFUSED,
        UNINSTALL_HOOK_ENTRY_UNPROVEN,
    )
    from apm_cli.integration.hook_ownership import (
        edited_entries_left_by_removal,
        lock_hook_markers,
        refused_uninstall_hook_configs,
        unproven_hook_files,
    )

    user_scope = scope["user_scope"]
    packages = " ".join(scope["packages"]) or "<package>"
    kept = frozenset(scope.get("kept_paths") or ())

    def remedy(entry: Any) -> str:
        return scoped_uninstall_remedy(entry, packages, user_scope=user_scope)

    targets = uninstall_hook_targets(deploy_root, manifest_path, lockfile, user_scope=user_scope)
    refused = refused_uninstall_hook_configs(
        deploy_root, targets, lock_hook_markers(lockfile, removed_keys)
    )
    if refused:
        stop_refused_uninstall(
            logger,
            [f"Preserved managed hook path: {shown}" for shown in refused],
            remedy(UNINSTALL_HOOK_CONFIG_REFUSED),
        )
    # Files a selected-profile uninstall keeps are never a reason to refuse (#5602 review).
    removed_files = {
        path
        for key in removed_keys
        if lockfile is not None and (row := lockfile.get_dependency(key)) is not None
        for path in row.deployed_files
        if path not in kept
    }
    unproven = edited_entries_left_by_removal(
        deploy_root,
        targets,
        _SurvivingRows(lockfile, removed_keys),
        removed_files,
        refusing=True,
        owners=lock_hook_markers(lockfile, removed_keys),
    )
    unproven += unproven_hook_files(deploy_root, lockfile, removed_keys, targets, kept=kept)
    if unproven:
        stop_refused_uninstall(logger, unproven, remedy(UNINSTALL_HOOK_ENTRY_UNPROVEN))
    if not user_scope and (
        linked := refused_uninstall_mcp_configs(deploy_root, lockfile, removed_keys, manifest_path)
    ):
        from apm_cli.core.remediation import UNINSTALL_MCP_CONFIG_REFUSED

        stop_refused_uninstall(
            logger,
            [
                f"Preserved MCP config {shown}: APM does not write MCP config through symlinks"
                for shown in linked
            ],
            remedy(UNINSTALL_MCP_CONFIG_REFUSED),
            cleanup="MCP config",
        )
    if unreadable := unreadable_uninstall_mcp_configs(
        deploy_root, lockfile, removed_keys, manifest_path, user_scope=user_scope
    ):
        from apm_cli.core.remediation import UNINSTALL_MCP_CONFIG_UNREADABLE

        stop_refused_uninstall(
            logger, unreadable, remedy(UNINSTALL_MCP_CONFIG_UNREADABLE), cleanup="MCP config"
        )


def _declared_mcp_servers(deploy_root: Path, rows: Any) -> set[str] | None:
    """MCP server names the packages of lock *rows* declare; ``None`` if one is unknown.

    A package whose installed apm.yml is missing or unreadable is unknown, so a
    caller can fail closed rather than miss its servers (#5625).
    """
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.core.scope import manifest_file
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.models.apm_package import APMPackage

    names: set[str] = set()
    for row in rows:
        try:
            root = row.to_dependency_ref().get_install_path(deploy_root / APM_MODULES_DIR)
            manifest = manifest_file(root)
            if not manifest.is_file():
                return None
            package = APMPackage.from_apm_yml(manifest)
            names |= MCPIntegrator.get_server_names(package.get_mcp_dependencies())
        except (OSError, ValueError):
            return None
    return names


def _stale_mcp_servers(
    deploy_root: Path, manifest_path: Path, lockfile: Any, removed_keys: Any
) -> set[str] | None:
    """Servers this uninstall leaves undeclared, as stale cleanup computes them.

    A server the project manifest or a surviving package still declares stays
    (#5625 review), and a survivor whose manifest cannot be read keeps nothing,
    as in cleanup. ``None`` when a removed package's servers cannot be known.
    """
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.models.apm_package import APMPackage

    removed_rows = [lockfile.get_dependency(key) for key in removed_keys]
    removed = _declared_mcp_servers(deploy_root, [row for row in removed_rows if row])
    if removed is None:
        return None
    kept: set[str] = set()
    with contextlib.suppress(OSError, ValueError):
        kept |= MCPIntegrator.get_server_names(
            APMPackage.from_apm_yml(manifest_path).get_mcp_dependencies()
        )
    for row in _SurvivingRows(lockfile, removed_keys).get_all_dependencies():
        kept |= _declared_mcp_servers(deploy_root, [row]) or set()
    return removed - kept


def _project_mcp_config(deploy_root: Path, runtime: str) -> Path | None:
    """The project-scope MCP config *runtime*'s cleanup rewrites, or ``None``."""
    from apm_cli.factory import ClientFactory

    if runtime == "vscode":
        return deploy_root / ".vscode" / "mcp.json"
    try:
        client = ClientFactory.create_client(runtime, project_root=deploy_root, user_scope=False)
        return Path(client.peek_config_path())
    except (ValueError, OSError):
        return None


def _cleaned_mcp_runtimes(
    deploy_root: Path, lockfile: Any, removed_keys: Any, manifest_path: Path
) -> list[str]:
    """Runtimes whose MCP config this uninstall's stale cleanup rewrites.

    Those whose recorded servers include one the removal leaves undeclared
    (every recorded runtime when a removed package cannot be read).
    """
    recorded = getattr(lockfile, "mcp_target_servers", None) or {}
    if not isinstance(recorded, dict) or not recorded:
        return []
    declared = _stale_mcp_servers(deploy_root, manifest_path, lockfile, removed_keys)
    return [
        runtime
        for runtime, servers in sorted(recorded.items())
        if declared is None or declared & set(servers or ())
    ]


def unreadable_uninstall_mcp_configs(
    deploy_root: Path, lockfile: Any, removed_keys: Any, manifest_path: Path, *, user_scope: bool
) -> list[str]:
    """One line per MCP config cleanup would refuse after the removal (#5593, #5653).

    Asked in the uninstall preflight, before apm.yml or the lock change: an
    unparseable config, or a server table that is not an object, would stop
    the cleanup only after the package was gone. Read-only. Prune reuses it.
    """
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.user_config_reader import display_path, mcp_cleanup_refusal

    lines: list[str] = []
    for runtime in _cleaned_mcp_runtimes(deploy_root, lockfile, removed_keys, manifest_path):
        try:
            client = ClientFactory.create_client(
                runtime, project_root=deploy_root, user_scope=user_scope
            )
            path = (
                deploy_root / ".vscode" / "mcp.json"
                if runtime == "vscode"
                else Path(client.peek_config_path())
            )
        except (ValueError, OSError):
            continue
        shown = display_path(path, None if user_scope else deploy_root)
        if (refusal := mcp_cleanup_refusal(client, path, shown)) is not None:
            lines.append(refusal)
    return list(dict.fromkeys(lines))


def refused_uninstall_mcp_configs(
    deploy_root: Path, lockfile: Any, removed_keys: Any, manifest_path: Path
) -> list[str]:
    """Linked project MCP configs uninstall would clean a removed package's servers from (#5625).

    Only runtimes whose recorded servers include one a removed package
    declares are judged (all recorded runtimes when a removed package cannot
    be read); configs outside the project and user scope are out of scope.
    Read-only: uninstall and its dry run refuse before any change.
    """
    import os

    from apm_cli.integration.hook_ownership import named_link
    from apm_cli.utils.path_security import has_symlink_component

    named: list[str] = []
    for runtime in _cleaned_mcp_runtimes(deploy_root, lockfile, removed_keys, manifest_path):
        path = _project_mcp_config(deploy_root, runtime)
        if path is None or not os.path.lexists(path) or not path.is_relative_to(deploy_root):
            continue
        if has_symlink_component(deploy_root, path):
            named.append(named_link(path, path.relative_to(deploy_root).as_posix()))
    return list(dict.fromkeys(named))
