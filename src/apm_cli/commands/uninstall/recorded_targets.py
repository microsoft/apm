"""Targets uninstall reconciles after apm.yml changes its targets (#4636)."""

from __future__ import annotations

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
    deploy_root: Any, manifest_path: Any, lockfile: Any, *, user_scope: bool, removed_keys: Any = ()
) -> set[str] | None:
    """Names of the targets whose hook configs uninstall cleans, for its preflight (#5622).

    :func:`uninstall_hook_targets`, plus each target dropped from ``targets:``
    whose config still holds an entry of the removed *removed_keys*: the
    retirement cleans those too (R149), so the preflight must judge them.
    ``None`` whenever the selection is unknown (an unparseable manifest raises
    :class:`InvalidUninstallManifest`, or any error resolving the targets), so
    that preflight checks every target (fail closed).
    """
    from apm_cli.integration._hook_dropped_targets import dropped_hook_targets
    from apm_cli.integration.hook_ownership import lock_hook_markers

    try:
        targets = uninstall_hook_targets(
            deploy_root, manifest_path, lockfile, user_scope=user_scope, create_config=False
        )
        markers = lock_hook_markers(lockfile, removed_keys)
        targets += dropped_hook_targets(deploy_root, targets, markers, user_scope, recorded=True)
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
    remedy: str | None,
    *,
    cleanup: str = "managed hook",
    command: str = "Uninstall",
) -> None:
    """Name each refusal, say nothing changed, give the remedy, exit 1 (R42, R94b, #5625).

    *command* is ``Prune`` when prune refuses through the same owner (R171a).
    *remedy* is ``None`` when each line already carries it (I9, R171c).
    """
    import sys

    for line in lines:
        logger.warning(line)
    logger.warning(
        f"{command} stopped: {cleanup} cleanup is incomplete; apm.yml, apm.lock.yaml "
        "and deployed files were not changed."
    )
    if remedy:
        logger.progress(remedy)
    logger.error(f"{command} refused before any change.")
    sys.exit(1)


def scoped_uninstall_remedy(
    entry: Any, packages: str, *, user_scope: bool, trust_lockfile: bool = False
) -> str:
    """*entry*'s sentence for retrying this uninstall as given (``-g``, ``--trust-lockfile`` kept).

    Without the flag the retry of an uninstall whose deployment evidence is gone
    fails the evidence checks, so the printed command carries it (#5677 review).
    """
    bound = entry.bind(packages=packages)
    if user_scope or trust_lockfile:
        flag = " --trust-lockfile" if trust_lockfile else ""
        bound = bound.with_command(f"apm uninstall{' -g' if user_scope else ''} {packages}{flag}")
    return bound.sentence() + _typed_step(packages)


def _typed_step(packages: str) -> str:
    """What to type in place of a package the retry shows as <your-package> (5049858627)."""
    from ...utils.credential_rendering import unrecorded_package_step

    return unrecorded_package_step(packages)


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
        logger.warning(
            f"{line}. Uninstall would stop before any change. "
            f"{remedy.sentence()}{_typed_step(packages)}"
        )
        return
    stop_refused_uninstall(logger, [line], remedy.sentence() + _typed_step(packages))


def refuse_refused_hook_cleanup(
    deploy_root: Path, manifest_path: Path, lockfile: Any, removed_keys: Any, logger: Any, **scope
) -> None:
    """Exit 1 before any change when hook cleanup would refuse or keep a removed package's hooks.

    Uninstall would write apm.yml and drop lock rows before its hook sync met
    a linked config (#5593), and would leave behind a hook entry or file it
    cannot prove it wrote (R94b: edited, or unrecorded). Asked first, either
    refusal changes nothing, so the package keeps its declaration and lock row
    and a rerun retries; ``--dry-run`` reports the same refusal. *scope*
    carries ``user_scope``, ``packages`` and ``trust_lockfile``.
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
    from ...utils.credential_rendering import UNPRINTED_PACKAGE, printable_package, shell_words

    printed = [printable_package(p) for p in scope["packages"]]
    packages = shell_words(printed, placeholder=UNPRINTED_PACKAGE) or "<package>"
    kept = frozenset(scope.get("kept_paths") or ())

    def remedy(entry: Any) -> str:
        trust = bool(scope.get("trust_lockfile"))
        return scoped_uninstall_remedy(entry, packages, user_scope=user_scope, trust_lockfile=trust)

    try:
        targets = uninstall_hook_targets(
            deploy_root, manifest_path, lockfile, user_scope=user_scope, create_config=False
        )
    except InvalidUninstallManifest as exc:
        if not (lockfile and removed_keys):
            return  # nothing locked to clean: uninstall goes on as before (R132r)
        _refuse_invalid_manifest(manifest_path, exc, logger, packages, scope)
        return
    from apm_cli.integration._hook_dropped_targets import dropped_hook_targets

    # A target dropped from targets: still holding a removed entry is judged too (R149, R1);
    # its edited entries stay kept and named by the retirement (R161a), never refused here.
    markers = lock_hook_markers(lockfile, removed_keys)
    dropped = dropped_hook_targets(deploy_root, targets, markers, user_scope, recorded=True)
    unparseable: list[str] = []
    unfollowable: list[str] = []
    refused = refused_uninstall_hook_configs(
        deploy_root, [*targets, *dropped], unparseable, unfollowable
    )
    if unfollowable:  # the -g link refusal, one line per link (#7321, #7279's shape)
        import sys

        for line in unfollowable[:-1]:
            logger.error(f"Uninstall stopped: {line}")
        logger.error(f"Uninstall stopped: {unfollowable[-1]} No APM writes were made.")
        sys.exit(1)
    if unparseable or refused:  # one block: each config named once, one remedy (#5609)
        stop_refused_uninstall(
            logger,
            [*unparseable, *(f"Preserved managed hook path: {shown}" for shown in refused)],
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
    removed_files |= _claimed_hook_configs(lockfile, removed_keys, targets, scope)
    left = (deploy_root, targets, _SurvivingRows(lockfile, removed_keys), removed_files)
    owners = lock_hook_markers(lockfile, removed_keys)
    users: list[str] = []
    unproven = edited_entries_left_by_removal(*left, refusing=True, owners=owners, users=users)
    unproven += unproven_hook_files(deploy_root, lockfile, removed_keys, targets, kept=kept)
    if unproven:
        stop_refused_uninstall(logger, unproven, remedy(UNINSTALL_HOOK_ENTRY_UNPROVEN))
    # Nothing refused: what cleanup still keeps is a user's twin, named once by the one
    # owner that also holds the script it runs (R189 rule F, R189c; memoized per command).
    from apm_cli.integration.hook_merge_keeps import name_former_twins

    name_former_twins(deploy_root, targets, removed_files, logger.warning)
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("uninstall-user-hook-entries")
    for line in users:  # a user's own entry in a removed slot: kept, named once (S27)
        if named is None or line not in named:
            logger.warning(line)
            if named is not None:
                named[line] = True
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
    deploy_root: Path,
    lockfile: Any,
    removed_keys: Any,
    manifest_path: Path,
    *,
    user_scope: bool,
    unprovable: bool = False,
) -> list[str]:
    """Runtimes whose MCP config this uninstall's stale cleanup rewrites.

    Those whose ownership (``_cleanup_mcp_ownership``: recorded, or a legacy
    lock's adopted baseline) includes one of the single plan's stale servers
    (``uninstall_mcp_plan``, the derivation cleanup itself uses); every owning
    runtime when the plan cannot be derived (fail closed). With *unprovable*
    (the readability leg), a legacy lock with stale servers judges every
    runtime: adoption reads only a config it can parse, so an unreadable one
    may hold a stale server and cannot be proven not to (#5653).
    """
    from apm_cli.integration.user_config_reader import unnamed_view_reads

    with unnamed_view_reads():
        ownership = _cleanup_mcp_ownership(deploy_root, lockfile, user_scope=user_scope)
        legacy = unprovable and not _records_mcp_ownership(lockfile)
        if not ownership and not legacy:
            return []
        from .mcp_plan import uninstall_mcp_plan

        try:  # the plan cleanup reads; unreadable state judges every runtime (fail closed)
            plan = uninstall_mcp_plan(
                deploy_root, manifest_path, lockfile, removed_keys, user_scope=user_scope
            )
            stale = plan.stale if plan is not None else frozenset()
        except Exception:
            stale = None
    runtimes = [
        runtime
        for runtime, servers in sorted(ownership.items())
        if stale is None or stale & set(servers or ())
    ]
    if legacy and (stale is None or stale):
        from apm_cli.factory import ClientFactory

        runtimes += [r for r in sorted(ClientFactory.supported_clients()) if r not in runtimes]
    return runtimes


def _records_mcp_ownership(lockfile: Any) -> bool:
    """Whether *lockfile* records per-runtime MCP ownership (an older APM did not)."""
    recorded = getattr(lockfile, "mcp_target_servers", None)
    return bool(recorded) or bool(getattr(lockfile, "_mcp_target_servers_present", False))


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
    for runtime in _cleaned_mcp_runtimes(
        deploy_root, lockfile, removed_keys, manifest_path, user_scope=user_scope, unprovable=True
    ):
        try:
            client = ClientFactory.create_client(
                runtime, project_root=deploy_root, user_scope=user_scope
            )
            path = (
                deploy_root / ".vscode" / "mcp.json"
                if runtime == "vscode"
                else Path(client.peek_config_path())
            )
        except (ValueError, OSError, NotImplementedError, KeyError):
            continue  # a runtime with no config at this scope has nothing to judge
        shown = display_path(path, None if user_scope else deploy_root)
        if (refusal := mcp_cleanup_refusal(client, path, shown)) is not None:
            lines.append(refusal)
    return list(dict.fromkeys(lines))


def refused_uninstall_mcp_configs(
    deploy_root: Path, lockfile: Any, removed_keys: Any, manifest_path: Path
) -> list[str]:
    """Linked project MCP configs uninstall would clean a removed package's servers from (#5625).

    Only runtimes whose recorded servers include one cleanup will remove are
    judged, by the plan cleanup itself reads (:func:`uninstall_mcp_plan`; all
    recorded runtimes when it cannot be read); configs outside the project and
    user scope are out of scope.
    Read-only: uninstall and its dry run refuse before any change.
    """
    from apm_cli.integration.hook_ownership import named_link
    from apm_cli.utils.path_security import first_symlink_component

    named: list[str] = []
    for runtime in _cleaned_mcp_runtimes(
        deploy_root, lockfile, removed_keys, manifest_path, user_scope=False
    ):
        path = _project_mcp_config(deploy_root, runtime)
        if path is None or not path.is_relative_to(deploy_root):
            continue
        try:  # a linked parent refuses as cleanup does, even with no config file in it
            link = first_symlink_component(deploy_root, path)
        except (OSError, ValueError):
            link = path
        if link is not None:
            named.append(named_link(link, link.relative_to(deploy_root).as_posix()))
    return list(dict.fromkeys(named))


def _cleanup_mcp_ownership(
    deploy_root: Path, lockfile: Any, *, user_scope: bool = False
) -> dict[str, set[str]]:
    """Per-runtime MCP ownership exactly as uninstall cleanup resolves it.

    A lock without ``mcp_target_servers`` adopts its exact legacy baseline
    through ``resolve_mcp_target_servers`` (cleanup's owner), so a legacy lock
    is judged too (#5625 review).
    """
    from apm_cli.install.mcp.ownership import resolve_mcp_target_servers

    recorded = getattr(lockfile, "mcp_target_servers", None) or {}
    recorded = recorded if isinstance(recorded, dict) else {}
    return resolve_mcp_target_servers(
        recorded_target_servers={runtime: set(names or ()) for runtime, names in recorded.items()},
        ownership_present=bool(getattr(lockfile, "_mcp_target_servers_present", False)),
        server_names=set(getattr(lockfile, "mcp_servers", None) or ()),
        stored_configs=getattr(lockfile, "mcp_configs", None) or {},
        project_root=deploy_root,
        user_scope=user_scope,
    )


def _claimed_hook_configs(lockfile: Any, removed_keys: Any, targets: Any, scope: Any) -> set[str]:
    """The merged hook configs a removed package still claims hooks for (R133).

    A missing ``apm-hooks.json`` is lost evidence for these while the installed
    package still ships hooks (an unreadable or missing copy counts, fail closed).
    After a package dropped its hooks, even one still deploying an MCP server or
    another executable, APM removed the record itself and a remaining entry is
    the user's: kept and named once, its script held. Cost: one hook-directory
    listing per removed package.
    """
    from apm_cli.core.scope import InstallScope, get_modules_dir
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrator

    rows = [lockfile.get_dependency(key) for key in removed_keys] if lockfile is not None else []
    rows = [row for row in rows if row is not None]
    modules = get_modules_dir(
        InstallScope.USER if scope.get("user_scope") else InstallScope.PROJECT
    )

    def ships_hooks(row: Any) -> bool:
        # Hook evidence only: exec_status folds every executable kind (MCP, bins) together.
        try:
            package = row.to_dependency_ref().get_install_path(modules)
            return not package.is_dir() or bool(HookIntegrator().find_hook_files(package))
        except Exception:
            return True

    if not any(ships_hooks(row) for row in rows):
        return set()
    return {
        f"{target.root_dir}/{config.config_filename}"
        for target in targets or ()
        if (config := _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))) is not None
    }
