"""Shared MCP and LSP reconciliation after package installation."""

from __future__ import annotations

from collections.abc import Callable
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
    from apm_cli.models.results import InstallResult
    from apm_cli.native_plugins.scopes import NativeRoutes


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
    # The --runtime filter and MCP decision the writers used (team projected, #7570).
    runtime: str | None = None
    mcp_decision: EffectiveTargetDecision | None = None
    # Runtimes where MCP actually wrote or verified a server (#7636).
    configured_mcp_runtimes: frozenset[str] = frozenset()

    def reconciled_runtimes(
        self, *, user_scope: bool, exclude: str | None = None
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The MCP runtimes and the LSP runtimes this reconciliation wrote or verified.

        A narrowed ``--target`` (or ``--runtime``) leaves an earlier run's rows for
        the runtimes it did not select in the lockfile; only these runtimes' rows are
        this run's (#7635). They are the ones each writer used: the team-projected
        ``--runtime``, else MCP's own decision and the team's LSP targets, kept apart
        so one writer's set never vouches for the other's rows (#7570). A run whose
        target decision names no runtime (user scope with no declared or configured
        target) vouches only for the runtimes where MCP actually wrote or verified a
        server (#7636), and otherwise for none (#2796 as on v1.0.0). An ``--exclude``d
        runtime is one the writers skipped, an explicit ``--runtime`` included: it
        vouches for nothing.
        """
        from apm_cli.install.overlay_services import personal_only_projection

        decision = self.target_decision
        if self.runtime:  # a personal-only list skipped the MCP writer: it vouches for none
            mcp = [] if personal_only_projection(self.mcp_decision) else [self.runtime]
            lsp = [self.runtime]
        elif decision is None:
            return frozenset(), frozenset()
        else:
            mcp_targets = (self.mcp_decision or decision).runtime_targets_for_scope(
                user_scope=user_scope
            )
            mcp = list(self.configured_mcp_runtimes) if mcp_targets is None else list(mcp_targets)
            lsp = list(decision.lsp_targets or ())
        if exclude:
            from apm_cli.integration.mcp_user_scope_runtimes import filter_excluded_mcp_runtimes

            mcp = filter_excluded_mcp_runtimes(mcp, exclude)
            lsp = filter_excluded_mcp_runtimes(lsp, exclude)
        return frozenset(mcp), frozenset(lsp)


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
    claude_native_keys: NativeRoutes | None = None,
    frozen_disposition: FrozenDisposition,
    judge_unmanaged_files: bool = False,
) -> ServiceIntegrationResult:
    """Resolve once, then reconcile package-declared MCP and LSP services.

    *judge_unmanaged_files* judges ``unmanaged_files`` on the config files
    about to be written, for an install no earlier gate judged (#4956).
    """
    from apm_cli.core.scope import InstallScope, get_modules_dir
    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.install.lsp import run_lsp_integration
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

    from apm_cli.install.lsp.integration import lsp_target_config, prepare_lsp_integration

    # Shared MCP/LSP files are the team's: personal harnesses are left out (S4).
    from apm_cli.install.overlay_services import (
        mcp_service_decision,
        team_service_decision,
        team_service_runtime,
    )

    requested = target_decision
    target_decision = team_service_decision(ctx, target_decision, apm_package)
    # An explicit MCP list is exact; LSP keeps the team projection above (#7278).
    mcp_decision = mcp_service_decision(ctx, requested, apm_package, team=target_decision)
    runtime = team_service_runtime(ctx.runtime, requested, target_decision, ctx.logger)
    apm_modules_path = get_modules_dir(ctx.scope)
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
            target_context=(apm_config, mcp_decision, ctx.scope),
            runtime=runtime,
        )
    prepared_mcp = None
    resolved_mcp_targets = None
    frozen_unrecorded: frozenset[tuple[str, str]] = frozenset()
    if frozen_disposition.withhold_lockfile_writes:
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
        )
        # Resolved (and announced) once: the MCP install below reuses it.
        resolved_mcp_targets = (
            resolve_mcp_targets(
                runtime=runtime,
                exclude=ctx.exclude,
                apm_config=apm_config,
                project_root=ctx.project_root,
                user_scope=ctx.scope is InstallScope.USER,
                explicit_target=mcp_decision.value if mcp_decision else explicit_target,
                target_decision=mcp_decision,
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
    from apm_cli.install.mcp.adopted_entries import capture_reconciled_mcp_runtimes
    from apm_cli.install.mcp.ownership import frozen_unrecorded_mcp_pairs
    from apm_cli.install.mcp.write_receipts import journal_mcp_writes
    from apm_cli.install.phases.policy_gate import direct_mcp_policy_brought

    lock_before_mcp = _staged_lockfile_state(lock_path)
    with (
        frozen_unrecorded_mcp_pairs(frozen_unrecorded),
        journal_mcp_writes(
            ctx.project_root, user_scope=ctx.scope is InstallScope.USER, logger=ctx.logger
        ),
        capture_reconciled_mcp_runtimes() as configured_mcp_runtimes,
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
            explicit_target=mcp_decision.value if mcp_decision else None,
            target_decision=mcp_decision,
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
    from apm_cli.install.overlay_services import name_personal_service_targets, personal_mcp_skipped

    recorded = bool(mcp_deps or old_mcp_servers) or personal_mcp_skipped()  # (#7278)
    name_personal_service_targets(
        requested, mcp_decision, ctx.logger, writes=recorded or _stages_mcp(lock_path)
    )
    return ServiceIntegrationResult(
        mcp_count,
        lsp_count,
        target_decision,
        runtime,
        mcp_decision,
        frozenset(configured_mcp_runtimes),
    )


def service_deploying_owners(
    lock_path: Path,
    *,
    mcp: bool,
    lsp: bool,
    runtimes: tuple[frozenset[str], frozenset[str]],
    project_root: Path | None = None,
    user_scope: bool = False,
) -> frozenset[str]:
    """Declaring packages whose MCP or LSP servers reconciliation left on a target (#7559).

    Read from the lockfile the stage staged, or under ``--frozen`` verified: a
    server counts when a target lists it and its provenance names a dependency.
    Only the services this run's ``--only`` mode reconciles, on the *runtimes* it
    reconciled, count: other rows are a prior run's (#7635). *runtimes* holds the
    MCP set then the LSP set; each writer's rows match only its own (#7570). A root
    MCP server carries no provenance, a root
    LSP server names ``project:.`` and a local bundle names ``bundle:``: none counts.
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.mcp_config_view import BUNDLE_MCP_OWNER_PREFIX

    lock = LockFile.read(lock_path)
    if lock is None:
        return frozenset()
    mcp_runtimes, lsp_runtimes = runtimes
    rows: list[tuple[Any, Any, Any, frozenset[str]]] = []
    if mcp:
        from apm_cli.install.mcp.ownership import resolve_mcp_target_servers

        # A legacy lock records no ownership: the MCP writer adopts the exact baselines
        # in memory (a --frozen run never writes them), so its claims count too.
        mcp_targets = resolve_mcp_target_servers(
            recorded_target_servers={k: set(v) for k, v in lock.mcp_target_servers.items()},
            ownership_present=lock._mcp_target_servers_present,
            server_names=set(lock.mcp_servers),
            stored_configs=lock.mcp_configs,
            project_root=project_root,
            user_scope=user_scope,
        )
        rows.append((mcp_targets, lock.mcp_config_provenance, _mcp_dependency, mcp_runtimes))
    if lsp:
        rows.append(
            (lock.lsp_target_servers, lock.lsp_config_provenance, _lsp_dependency, lsp_runtimes)
        )
    owners: set[str] = set()
    for target_servers, provenance, names_dependency, selected_runtimes in rows:
        selected = {
            server
            for runtime, servers in target_servers.items()
            if runtime in selected_runtimes
            for server in servers
        }
        for name in selected:
            declared = provenance.get(name) or ()
            for owner in (declared,) if isinstance(declared, str) else declared:
                if names_dependency(owner, BUNDLE_MCP_OWNER_PREFIX):
                    owners.add(owner)
    return frozenset(owners)


def _mcp_dependency(owner: str, bundle_prefix: str) -> bool:
    return not owner.startswith(bundle_prefix)


def _lsp_dependency(owner: str, _bundle_prefix: str) -> bool:
    return owner.startswith("package:")


def _stages_mcp(lock_path: Path) -> bool:
    """Whether the lockfile this command staged records an MCP server (in memory)."""
    from apm_cli.deps.lockfile_write_authority import staged_lockfile_document

    staged = staged_lockfile_document(lock_path)
    document = staged.document if staged is not None else None
    return isinstance(document, dict) and bool(document.get("mcp_servers"))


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
        # --frozen writes no lockfile: the command runs this once the pipeline returns.
        frozen = options.get("frozen_disposition")
        self.after_pipeline = frozen is not None and frozen.withhold_lockfile_writes is True
        self.result: ServiceIntegrationResult | None = None
        self.failure: Exception | None = None
        # Declaring packages whose servers the stage left on a target (#7559).
        self.deploying_owners: frozenset[str] | None = None

    def settle(self, install_result: InstallResult | None) -> ServiceIntegrationResult:
        """Return the reconciliation result, raising the failure the pipeline deferred."""
        if self.failure is not None:
            raise self.failure
        return self.result or self(install_result)

    def __call__(self, install_result: InstallResult | None) -> ServiceIntegrationResult:
        # The result is cached only once the verdict is settled (#7570 review).
        try:
            result = self._reconcile(install_result)
            self.deploying_owners = self._settle_verdict(install_result, result)
        except Exception as error:
            self.failure = error
            raise
        self.result = result
        return result

    def _settle_verdict(
        self, install_result: InstallResult | None, result: ServiceIntegrationResult
    ) -> frozenset[str]:
        """Settle the #2796 verdict on the servers *result* left on a target (#7559)."""
        from apm_cli.install.outcome import service_verdict_pending, settle_service_deployments

        if not service_verdict_pending(install_result):
            return frozenset()
        from apm_cli.core.scope import InstallScope

        mode = self._ctx.install_mode
        owners = service_deploying_owners(
            self._options["lock_path"],
            mcp=mode is not InstallMode.APM,
            lsp=mode is InstallMode.ALL,
            runtimes=result.reconciled_runtimes(
                user_scope=self._ctx.scope is InstallScope.USER, exclude=self._ctx.exclude
            ),
            project_root=self._ctx.project_root,
            user_scope=self._ctx.scope is InstallScope.USER,
        )
        settle_service_deployments(install_result, owners)
        return owners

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
