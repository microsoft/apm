"""Shared MCP and LSP reconciliation after package installation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from apm_cli.constants import InstallMode

if TYPE_CHECKING:
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.service import FrozenDisposition
    from apm_cli.integration.service_sources import EffectiveServiceSource
    from apm_cli.models.results import InstallResult


class ServiceCommandContext(Protocol):
    """Command fields consumed by native service reconciliation."""

    project_root: Path
    scope: InstallScope
    install_mode: InstallMode
    logger: InstallLogger
    runtime: str | None
    exclude: str | None
    trust_transitive_mcp: bool
    no_policy: bool
    verbose: bool
    force: bool
    exec_allow_map: dict[str, dict[str, bool]] | None
    exec_allow_resolved: bool


@dataclass(frozen=True)
class ServiceIntegrationResult:
    """Counts and the shared target decision produced by reconciliation."""

    mcp_count: int
    lsp_count: int
    target_decision: EffectiveTargetDecision | None


def _persistent_package_service_sources(
    sources: Mapping[str, EffectiveServiceSource], modules_dir: Path, *, publish: bool
) -> dict[str, EffectiveServiceSource]:
    from apm_cli.models.apm_package import APMPackage

    routed = dict(sources)
    for key, source in sources.items():
        manifest = source.manifest(key)
        if not manifest.is_file():
            continue
        package = APMPackage.from_apm_yml(manifest, create_config=False)
        if package.get_mcp_dependencies() or package.get_lsp_dependencies():
            routed[key] = source.persistent(modules_dir, publish=publish)
    return routed


def root_lsp_readback_mismatches(lockfile: LockFile, project_root: Path) -> list[str]:
    """Verify project-owned LSP entries through the existing target renderer."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.install.lsp.integration import _PROJECT_LSP_OWNER
    from apm_cli.models.apm_package import APMPackage

    package = APMPackage.from_apm_yml(manifest_file(project_root), create_config=False)
    dependencies = package.get_lsp_dependencies()
    return _lsp_readback_mismatches(lockfile, project_root, dependencies, _PROJECT_LSP_OWNER)


def _lsp_readback_mismatches(lockfile, project_root, dependencies, owner):
    from apm_cli.integration.lsp_integrator import LSPIntegrator

    declared = LSPIntegrator.get_server_configs(dependencies)
    names = {
        name
        for name, recorded_owner in lockfile.lsp_config_provenance.items()
        if recorded_owner == owner
    }
    mismatches = {
        name
        for name in names
        if name not in declared or lockfile.lsp_configs.get(name) != declared[name]
    }
    represented = set()
    for target, servers in lockfile.lsp_target_servers.items():
        owned = names.intersection(servers)
        if owned:
            represented.update(owned)
            matches = LSPIntegrator.matching_entry_names(
                dependencies, target, project_root=project_root, user_scope=False
            )
            mismatches.update(owned - matches)
    return sorted(mismatches | (names - represented))


def verify_retained_package_lsp(lockfile, project_root, modules_dir, key, source, allow_map):
    """Verify the canonical owner and live target config of an admitted declaration."""
    from apm_cli.install.lsp.integration import package_lsp_owner
    from apm_cli.integration.lsp_integrator import LSPIntegrator
    from apm_cli.integration.service_sources import ServiceSourceError
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.security.executables import (
        exec_map_authorizes_all,
        locked_dependency_approval_keys,
        package_type_approved,
    )

    locked = lockfile.get_dependency(key)
    manifest = source.manifest(key, locked)
    if not manifest.is_file():
        return
    declarations = APMPackage.from_apm_yml(manifest, create_config=False).get_lsp_dependencies()
    if not declarations:
        return
    if locked is None:
        raise ServiceSourceError(f"{key}: missing retained package LSP ownership")
    approval_keys = locked_dependency_approval_keys(locked)
    if exec_map_authorizes_all(allow_map) or not package_type_approved(
        allow_map, approval_keys, "lsp"
    ):
        raise ServiceSourceError(f"{key}: retained package LSP consent is missing")
    durable = source.persistent(modules_dir, publish=False)
    dependencies = [
        replace(
            dep,
            resolved_by=key,
            approval_keys=approval_keys,
        )
        for dep in LSPIntegrator.render_package_paths(declarations, durable, modules_dir)
    ]
    names = {dep.name for dep in dependencies}
    owned_targets = {
        target
        for target, servers in lockfile.lsp_target_servers.items()
        if names.intersection(servers)
    }
    if (
        len(names) != len(dependencies)
        or owned_targets not in ({"copilot"}, {"claude"}, {"opencode"})
        or not names.issubset(lockfile.lsp_target_servers[next(iter(owned_targets))])
    ):
        raise ServiceSourceError(f"{key}: incomplete retained package LSP evidence")
    owner = package_lsp_owner(key)
    if any(lockfile.lsp_config_provenance.get(name) != owner for name in names):
        raise ServiceSourceError(f"{key}: retained package LSP ownership differs")
    mismatches = _lsp_readback_mismatches(lockfile, project_root, dependencies, owner)
    if mismatches:
        raise ServiceSourceError(
            f"{key}: retained package LSP configuration differs for {', '.join(mismatches)}"
        )


def verify_retained_package_mcp(lockfile, project_root, modules_dir, key, source, allow_map):
    """Verify the canonical MCP claims and live adapter-owned configuration."""
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import written_native_hash
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.integration.service_sources import ServiceSourceError, render_effective_mcp_paths
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.native_plugins.layout import checked_prepared_path
    from apm_cli.security.executables import locked_dependency_approval_keys, package_type_approved
    from apm_cli.security.trust import McpAdmission

    locked = lockfile.get_dependency(key)
    path = source.manifest(key, locked)
    if not path.is_file():
        return
    declarations = APMPackage.from_apm_yml(path, create_config=False).get_mcp_dependencies()
    if not declarations:
        return
    if locked is None or not package_type_approved(allow_map, (key,), "mcp"):
        raise ServiceSourceError(f"{key}: retained package MCP consent or ownership is missing")
    trust_context = getattr(allow_map, "trust_context", None)
    if trust_context is None:
        raise ServiceSourceError(f"{key}: retained package MCP trust context is missing")
    admission = McpAdmission(trust_context)
    durable = source.persistent(modules_dir, publish=False)

    names = {declaration.name for declaration in declarations}
    targets = {
        target
        for target, servers in lockfile.mcp_target_servers.items()
        if names.intersection(servers)
    }
    if targets not in ({"copilot"}, {"claude"}, {"intellij"}):
        raise ServiceSourceError(f"{key}: incomplete retained package MCP target ownership")
    target = next(iter(targets))
    client = ClientFactory.create_client(target, project_root=project_root, user_scope=False)
    try:
        checked_prepared_path(Path(client.get_config_path()))
        existing = MCPConflictDetector(client).get_existing_server_configs()
    except (OSError, TypeError, ValueError) as exc:
        raise ServiceSourceError(
            f"{key}: cannot verify retained package MCP configuration"
        ) from exc
    receipts = DeploymentLedgerCodec.mcp_native_hashes(lockfile).get(target, {})
    aliases = locked_dependency_approval_keys(locked)
    for declaration in declarations:
        if not admission.admit(admission.subject(locked, declaration, aliases)).allowed:
            raise ServiceSourceError(f"{key}: retained package MCP consent is missing")
        expected = render_effective_mcp_paths(declaration, durable, modules_dir)
        name = expected.name
        if (
            lockfile.mcp_config_provenance.get(name) != key
            or name not in lockfile.mcp_target_servers[target]
            or lockfile.mcp_configs.get(name) != expected.to_dict()
        ):
            raise ServiceSourceError(
                f"{key}: retained package MCP ownership or declaration differs"
            )
        info = MCPIntegrator._build_self_defined_info(expected)
        actual = existing.get(name)
        if (
            not isinstance(actual, dict)
            or not client.matches_managed_server_config(actual, client.render_server_config(info))
            or not receipts.get(name)
            or written_native_hash(client, name, requested_info=info, existing_configs=existing)
            != receipts[name]
        ):
            raise ServiceSourceError(
                f"{key}: retained package MCP configuration differs for {name}"
            )


def verify_package_service_source(lock, project_root, modules_path, key, source, allow_map):

    verify_retained_package_lsp(lock, project_root, modules_path, key, source, allow_map)
    verify_retained_package_mcp(lock, project_root, modules_path, key, source, allow_map)


def _verify_retained_services(ctx, sources, modules_path, lock):
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.integration.service_sources import ServiceSourceError

    for key, source in sources.items():
        try:
            verify_package_service_source(
                lock, ctx.project_root, modules_path, key, source, ctx.exec_allow_map
            )
        except ServiceSourceError as exc:
            raise RequiredIntegrationError(str(exc)) from exc


def run_service_integrations(  # noqa: PLR0913
    ctx: ServiceCommandContext,
    *,
    apm_package: Any,
    mcp_deps: list[Any],
    lock_path: Path,
    existing_lock: LockFile | None,
    old_mcp_servers: set[str],
    old_mcp_configs: dict[str, Any],
    old_mcp_provenance: dict[str, str | list[str]],
    old_mcp_target_servers: dict[str, list[str]],
    old_mcp_target_servers_present: bool,
    diagnostics: Any,
    explicit_target: str | list[str] | None,
    target_decision: EffectiveTargetDecision | None,
    active_package_keys: frozenset[str] | None = None,
    claude_native_keys: frozenset[str] = frozenset(),
    frozen_disposition: FrozenDisposition,
    effective_sources: Mapping[str, EffectiveServiceSource] | None = None,
    judge_unmanaged_files: bool = False,
) -> ServiceIntegrationResult:
    """Resolve once, then reconcile package-declared MCP and LSP services.

    *judge_unmanaged_files* judges ``unmanaged_files`` on the config files
    about to be written, for an install no earlier gate judged (#4956).
    """
    from apm_cli.core.scope import InstallScope, get_modules_dir
    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.install.errors import RequiredIntegrationError
    from apm_cli.install.lsp import run_lsp_integration
    from apm_cli.install.lsp.integration import _PROJECT_LSP_OWNER
    from apm_cli.install.mcp import run_mcp_integration

    should_install_mcp = ctx.install_mode != InstallMode.APM
    should_install_lsp = ctx.install_mode is InstallMode.ALL
    lsp_deps = apm_package.get_lsp_dependencies()
    if not isinstance(lsp_deps, list):
        ctx.logger.verbose_detail("LSP dependencies were not a list; defaulting to empty")
        lsp_deps = []
    old_lsp_servers = set(existing_lock.lsp_servers) if existing_lock else set()
    if (
        target_decision is None
        and (should_install_mcp or should_install_lsp)
        and (mcp_deps or lsp_deps or old_mcp_servers or old_lsp_servers)
    ):
        target_decision = resolve_package_target_decision(
            ctx.project_root,
            package=apm_package,
            explicit_target=explicit_target,
            user_scope=ctx.scope is InstallScope.USER,
        )

    from apm_cli.install.harness_overlay import team_service_decision
    from apm_cli.install.lsp.integration import lsp_target_config, prepare_lsp_integration

    # Shared MCP/LSP files are the team's: personal harnesses are left out (S4).
    from apm_cli.install.overlay_services import team_service_runtime

    requested = target_decision
    target_decision = team_service_decision(ctx, target_decision, apm_package)
    runtime = team_service_runtime(ctx.runtime, requested, target_decision, ctx.logger)
    apm_modules_path = get_modules_dir(ctx.scope)
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.service_sources import upstream_service_sources

    staged = LockFile.read(lock_path)
    if staged is not None:
        effective_sources = {
            **(effective_sources or {}),
            **upstream_service_sources(staged, apm_modules_path),
        }
    if effective_sources:
        effective_sources = _persistent_package_service_sources(
            effective_sources,
            apm_modules_path,
            publish=not frozen_disposition.withhold_lockfile_writes,
        )
    apm_config = lsp_target_config(apm_package)
    selected_target = target_decision.value if target_decision else explicit_target
    # Declared LSP without a capable target fails here, before any MCP or LSP
    # write (#3727).
    prepared_lsp = prepare_lsp_integration(
        apm_package=apm_package,
        apm_modules_path=apm_modules_path,
        lock_path=lock_path,
        project_root=ctx.project_root,
        should_install=should_install_lsp,
        existing_lock=existing_lock,
        diagnostics=diagnostics,
        executable_context=(ctx.exec_allow_map, ctx.exec_allow_resolved),
        no_policy=ctx.no_policy,
        user_scope=ctx.scope is InstallScope.USER,
        runtime=runtime,
        exclude=ctx.exclude,
        target_context=(apm_config, selected_target, ctx.scope),
        target_decision=target_decision,
        logger=ctx.logger,
        claude_native_keys=claude_native_keys,
        effective_sources=effective_sources,
    )
    from apm_cli.install.overlay_services import judged_service_writes

    # A server the target policy never judged is not written (#6608 FPpH4).
    prepared_lsp = replace(
        prepared_lsp,
        dependencies=judged_service_writes(
            prepared_lsp.dependencies, target_decision, ctx.logger, "LSP"
        ),
    )
    prepared_lsp.require_capable_target()
    from apm_cli.install.overlay_services import judge_unjudged_service_targets

    judge_unjudged_service_targets(
        ctx, target_decision, writes=bool(prepared_lsp.dependencies or mcp_deps)
    )
    if judge_unmanaged_files:
        from apm_cli.install.config_writes import refuse_unmanaged_service_writes

        refuse_unmanaged_service_writes(
            ctx,
            mcp_deps=mcp_deps,
            existing_lock=existing_lock,
            prepared_lsp=prepared_lsp,
            target_context=(apm_config, target_decision, ctx.scope),
            runtime=runtime,
        )
    prepared_mcp = None
    resolved_mcp_targets = None
    frozen_unrecorded: frozenset[tuple[str, str]] = frozenset()
    if frozen_disposition.withhold_lockfile_writes:
        if effective_sources and existing_lock:
            _verify_retained_services(ctx, effective_sources, apm_modules_path, existing_lock)
        if effective_sources and existing_lock and existing_lock.lsp_config_provenance:
            from apm_cli.install.service import frozen_services_error

            mismatches = root_lsp_readback_mismatches(existing_lock, ctx.project_root)
            if mismatches:
                raise frozen_services_error(
                    [f"  - Root LSP configuration differs for {name}" for name in mismatches]
                )
        from apm_cli.install.mcp.integration import prepare_mcp_integration
        from apm_cli.install.service import InstallService
        from apm_cli.integration.lsp_integrator import LSPIntegrator
        from apm_cli.integration.mcp_integrator import MCPIntegrator
        from apm_cli.integration.mcp_integrator_install import (
            mcp_servers_for_runtime,
            resolve_mcp_targets,
        )

        prepared_mcp = prepare_mcp_integration(
            apm_package=apm_package,
            mcp_deps=mcp_deps,
            apm_modules_path=apm_modules_path,
            lock_path=lock_path,
            should_install=should_install_mcp,
            trust_transitive_mcp=ctx.trust_transitive_mcp,
            logger=ctx.logger,
            diagnostics=diagnostics,
            allow_pending=False,
            active_package_keys=active_package_keys,
            user_scope=ctx.scope is InstallScope.USER,
            project_root=ctx.project_root,
            executable_context=(ctx.exec_allow_map, ctx.exec_allow_resolved),
            no_policy=ctx.no_policy,
            claude_native_keys=claude_native_keys,
            effective_sources=effective_sources,
        )
        # Resolved (and announced) once: the MCP install below reuses it.
        resolved_mcp_targets = (
            resolve_mcp_targets(
                runtime=runtime,
                exclude=ctx.exclude,
                apm_config=apm_config,
                project_root=ctx.project_root,
                user_scope=ctx.scope is InstallScope.USER,
                explicit_target=selected_target,
                target_decision=target_decision,
                scope=ctx.scope,
                logger=ctx.logger,
                verbose=ctx.verbose,
                console=None,
            )
            if should_install_mcp and prepared_mcp.dependencies
            else None
        )
        mcp_targets = list(resolved_mcp_targets.runtimes or ()) if resolved_mcp_targets else []
        # The command's structural frozen check already required this baseline,
        # unless nothing is declared and so nothing is locked (#4050).
        if existing_lock is None:
            from apm_cli.deps.lockfile import LockFile
            from apm_cli.install.plan import manifest_requires_lockfile

            if manifest_requires_lockfile(apm_package):
                raise RuntimeError("Frozen service integration requires the checked lockfile")
            existing_lock = LockFile()
        frozen_unrecorded = InstallService.enforce_frozen_services(
            existing_lock,
            mcp_servers=MCPIntegrator.get_server_names(prepared_mcp.dependencies),
            mcp_targets=mcp_targets or [],
            lsp_target_servers={
                target: LSPIntegrator.expressible_server_names(prepared_lsp.dependencies, target)
                - LSPIntegrator.matching_entry_names(
                    prepared_lsp.dependencies,
                    target,
                    project_root=ctx.project_root,
                    user_scope=ctx.scope is InstallScope.USER,
                )
                for target in prepared_lsp.target_runtimes or []
            },
            current_mcp=prepared_mcp.current_view,
            user_scope=ctx.scope is InstallScope.USER,
            project_root=ctx.project_root,
            mcp_declared_transports={
                dep.name: getattr(dep, "transport", None)
                for dep in prepared_mcp.dependencies
                if hasattr(dep, "name")
            },
            mcp_target_servers={
                target: mcp_servers_for_runtime(prepared_mcp.dependencies, target)
                for target in mcp_targets or []
            },
            mcp_native_runtimes={
                dep.name: dep.native_runtimes
                for dep in prepared_mcp.dependencies
                if getattr(dep, "native_runtimes", None)
            },
        )
    from apm_cli.install.mcp.ownership import frozen_unrecorded_mcp_pairs
    from apm_cli.install.mcp.write_receipts import journal_mcp_writes
    from apm_cli.install.phases.policy_gate import direct_mcp_policy_brought

    lock_before_mcp = _staged_lockfile_state(lock_path)
    with (
        frozen_unrecorded_mcp_pairs(frozen_unrecorded),
        journal_mcp_writes(
            ctx.project_root, user_scope=ctx.scope is InstallScope.USER, logger=ctx.logger
        ),
    ):
        mcp_count, mcp_apm_config = run_mcp_integration(
            apm_package=apm_package,
            mcp_deps=mcp_deps,
            apm_modules_path=apm_modules_path,
            lock_path=lock_path,
            old_mcp_servers=old_mcp_servers,
            old_mcp_configs=old_mcp_configs,
            old_mcp_provenance=old_mcp_provenance,
            old_mcp_target_servers=old_mcp_target_servers,
            old_mcp_target_servers_present=old_mcp_target_servers_present,
            project_root=ctx.project_root,
            user_scope=ctx.scope is InstallScope.USER,
            should_install=should_install_mcp,
            logger=ctx.logger,
            diagnostics=diagnostics,
            runtime=runtime,
            exclude=ctx.exclude,
            trust_transitive_mcp=ctx.trust_transitive_mcp,
            no_policy=ctx.no_policy,
            verbose=ctx.verbose,
            explicit_target=target_decision.value if target_decision else None,
            target_decision=target_decision,
            scope=ctx.scope,
            prepared=prepared_mcp,
            active_package_keys=active_package_keys,
            claude_native_keys=claude_native_keys,
            executable_context=(ctx.exec_allow_map, ctx.exec_allow_resolved),
            pre_install_lock=existing_lock,
            frozen=frozen_disposition.withhold_lockfile_writes,
            policy_enforced=getattr(ctx, "mcp_policy_enforced", False) is True,
            # The one server apm install --mcp adds (install/mcp/entry_integration.py).
            mcp_entry=getattr(ctx, "mcp_entry", None),
            resolved_targets=resolved_mcp_targets,
            # apm install <pkg> integrates only what the named packages add (#5555).
            targeted=named_install(ctx),
            effective_sources=effective_sources,
            # The pin rule judges the root servers the one owner selects (#6590).
            root_mcp_brought=direct_mcp_policy_brought(ctx),
        )
    lsp_count = run_lsp_integration(
        apm_package=apm_package,
        apm_modules_path=apm_modules_path,
        lock_path=lock_path,
        existing_lock=existing_lock,
        project_root=ctx.project_root,
        user_scope=ctx.scope is InstallScope.USER,
        should_install=should_install_lsp,
        logger=ctx.logger,
        diagnostics=diagnostics,
        runtime=runtime,
        exclude=ctx.exclude,
        target_context=(
            mcp_apm_config,
            target_decision.value if target_decision else None,
            ctx.scope,
        ),
        target_decision=target_decision,
        fail_on_write_error=True,
        effective_allow_executables=ctx.exec_allow_map,
        effective_allow_resolved=ctx.exec_allow_resolved,
        force=ctx.force,
        no_policy=ctx.no_policy,
        prepared=prepared_lsp,
        # MCP writes are recorded only by this command's lockfile (#4697).
        refuse_unwritten_conflict=_staged_lockfile_unchanged(lock_path, lock_before_mcp),
    )
    if effective_sources and not frozen_disposition.withhold_lockfile_writes:
        staged = LockFile.read(lock_path)
        _verify_retained_services(ctx, effective_sources, apm_modules_path, staged)
        if staged is not None and staged.lsp_servers:
            mismatches = _lsp_readback_mismatches(
                staged, ctx.project_root, lsp_deps, _PROJECT_LSP_OWNER
            )
            if mismatches:
                raise RequiredIntegrationError(
                    "Root LSP configuration differs for " + ", ".join(mismatches)
                )
    return ServiceIntegrationResult(mcp_count, lsp_count, target_decision)


def named_install(ctx: Any) -> bool:
    """Whether an install integrates only the named packages' MCP servers (#5555).

    The one decision this stage and the pipeline's preflight and preview read.
    """
    return bool(getattr(ctx, "only_packages", None))


def _staged_lockfile_state(lock_path: Path) -> object:
    """What this command has staged for *lock_path*, without emitting a staged document."""
    from apm_cli.deps.lockfile_write_authority import (
        staged_lockfile_document,
        staged_lockfile_text,
    )

    return staged_lockfile_document(lock_path) or staged_lockfile_text(lock_path)


def _staged_lockfile_unchanged(lock_path: Path, before: object) -> bool:
    """Whether the lockfile staged for *lock_path* still holds the text it held *before*."""
    from apm_cli.deps.lockfile_write_authority import StagedDocument

    after = _staged_lockfile_state(lock_path)
    if after is before:
        return True
    # Compare the state already read: never read the lockfile a second time.
    texts = [
        state.text() if isinstance(state, StagedDocument) else state for state in (before, after)
    ]
    return texts[0] == texts[1]


class ServiceReconciliation:
    """One install's MCP/LSP reconciliation, rendered as the install reports it.

    ``apm install`` hands it to the package pipeline, which calls it with the
    pre-commit result before native Claude registration commits the lockfile,
    so the install writes the lockfile once (#4329). When no pipeline ran it,
    the command calls it with the pipeline's result, or ``None``.
    """

    def __init__(
        self,
        ctx: Any,
        call_options: Callable[[InstallResult | None], dict[str, Any]],
        **options: Any,
    ) -> None:
        self._ctx = ctx
        # Options read from the pipeline's result at call time.
        self._call_options = call_options
        self._options = options
        self.result: ServiceIntegrationResult | None = None
        self.failure: Exception | None = None

    def settle(self, install_result: InstallResult | None) -> ServiceIntegrationResult:
        """Return the reconciliation result, raising the failure the pipeline deferred."""
        if self.failure is not None:
            raise self.failure
        return self.result or self(install_result)

    def __call__(self, install_result: InstallResult | None) -> ServiceIntegrationResult:
        try:
            self.result = self._reconcile(install_result)
        except Exception as error:
            self.failure = error
            raise
        return self.result

    def _reconcile(self, install_result: InstallResult | None) -> ServiceIntegrationResult:
        from apm_cli.install.commit_gate import refuse_blocked_mcp
        from apm_cli.install.errors import InstallFailureAlreadyRendered, RequiredIntegrationError
        from apm_cli.policy.install_preflight import PolicyBlockError

        ctx = self._ctx
        call_options = self._call_options(install_result)
        if ctx.update:
            from apm_cli.models.apm_package import clear_apm_yml_cache

            clear_apm_yml_cache()
        try:
            if install_result is not None and install_result.effective_patch_sources:
                call_options["effective_sources"] = install_result.effective_patch_sources
            # No pipeline ran, so no release gate judged these writes (#4956).
            return run_service_integrations(
                ctx,
                **call_options,
                **self._options,
                judge_unmanaged_files=install_result is None,
            )
        except PolicyBlockError as exc:
            refuse_blocked_mcp(ctx.logger, exc)
        except RequiredIntegrationError as exc:
            ctx.logger.error(str(exc))
            ctx.logger.render_summary()
            raise InstallFailureAlreadyRendered(str(exc)) from exc
