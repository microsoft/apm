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


class InvalidUninstallManifest(ValueError):
    """The manifest does not parse, so uninstall cannot resolve its hook targets."""


def uninstall_hook_targets(
    deploy_root: Path,
    manifest_path: Path,
    lockfile: Any,
    *,
    user_scope: bool,
    create_config: bool = True,
) -> list[Any]:
    """The targets whose merged hook configs uninstall cleans, as the engine resolves them.

    A read-only preflight passes ``create_config=False`` (#5622, AUD R113).
    """
    from apm_cli.integration.skill_layout import resolve_reintegration_targets
    from apm_cli.models.apm_package import APMPackage

    try:
        declared = list(APMPackage.from_apm_yml(manifest_path).canonical_targets)
    except Exception as exc:
        raise InvalidUninstallManifest(str(exc)) from exc  # refused before any change
    targets = resolve_reintegration_targets(
        deploy_root,
        user_scope=user_scope,
        explicit_target=declared or None,
        create_config=create_config,
    )
    return lock_recorded_targets(targets, lockfile)[0]


def cleanup_target_names(
    deploy_root: Any, manifest_path: Any, lockfile: Any, *, user_scope: bool
) -> set[str] | None:
    """Names of :func:`uninstall_hook_targets` for the non-regular-config preflight (#5622).

    ``None`` whenever the selection is unknown (an unparseable manifest raises
    :class:`InvalidUninstallManifest`, or any error resolving the targets), so
    that preflight checks every target (fail closed).
    """
    try:
        targets = uninstall_hook_targets(
            deploy_root, manifest_path, lockfile, user_scope=user_scope, create_config=False
        )
    except Exception:
        return None
    return {target.name for target in targets}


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
    logger: Any,
    lines: list[str],
    remedy: str,
    *,
    cleanup: str = "managed hook",
    command: str = "Uninstall",
) -> None:
    """Name each refusal, say nothing changed, give the remedy, exit 1 (R42, R94b, #5625).

    *command* is ``Prune`` when prune refuses through the same owner (R171a).
    """
    import sys

    for line in lines:
        logger.warning(line)
    logger.warning(
        f"{command} stopped: {cleanup} cleanup is incomplete; apm.yml, apm.lock.yaml "
        "and deployed files were not changed."
    )
    logger.progress(remedy)
    logger.error(f"{command} refused before any change.")
    sys.exit(1)


def scoped_uninstall_remedy(entry: Any, packages: str, *, user_scope: bool) -> str:
    """*entry*'s sentence for retrying this uninstall in its own scope (``-g`` kept)."""
    bound = entry.bind(packages=packages)
    if user_scope:
        bound = bound.with_command(f"apm uninstall -g {packages}")
    return bound.sentence()


def _refuse_invalid_manifest(
    manifest_path: Path, exc: Exception, logger: Any, packages: str, scope: dict
) -> None:
    """Name a manifest uninstall cannot resolve hook targets from; refuse before any write.

    Only when locked rows are removed, where the engine used to raise after
    editing apm.yml and the lock: the real run now exits 1 with nothing changed.
    A dry run names it once and keeps its exit code (R132r).
    """
    from apm_cli.core.remediation import UNINSTALL_MANIFEST_INVALID
    from apm_cli.utils.diagnostics import printable_ascii_text

    line = f"{manifest_path.name} is not valid: {printable_ascii_text(str(exc))}"
    remedy = UNINSTALL_MANIFEST_INVALID.bind(packages=packages, manifest=manifest_path.name)
    if scope.get("user_scope"):
        remedy = remedy.with_command(f"apm uninstall -g {packages}")
    if scope.get("dry_run"):
        logger.warning(f"{line}. Uninstall would stop before any change. {remedy.sentence()}")
        return
    stop_refused_uninstall(logger, [line], remedy.sentence())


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

    try:
        targets = uninstall_hook_targets(
            deploy_root, manifest_path, lockfile, user_scope=user_scope, create_config=False
        )
    except InvalidUninstallManifest as exc:
        if not (lockfile and removed_keys):
            return  # nothing locked to clean: uninstall goes on as before (R132r)
        _refuse_invalid_manifest(manifest_path, exc, logger, packages, scope)
        return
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

    recorded = getattr(lockfile, "mcp_target_servers", None) or {}
    if not isinstance(recorded, dict) or not recorded:
        return []
    declared = _stale_mcp_servers(deploy_root, manifest_path, lockfile, removed_keys)
    named: list[str] = []
    for runtime, servers in sorted(recorded.items()):
        if declared is not None and not declared & set(servers or ()):
            continue
        path = _project_mcp_config(deploy_root, runtime)
        if path is None or not os.path.lexists(path) or not path.is_relative_to(deploy_root):
            continue
        if has_symlink_component(deploy_root, path):
            named.append(named_link(path, path.relative_to(deploy_root).as_posix()))
    return list(dict.fromkeys(named))
