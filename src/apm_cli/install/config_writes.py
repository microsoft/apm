"""Config files an install writes through server ownership (#4956).

MCP and LSP server entries land in a runtime's config (``.kiro/settings/mcp.json``,
``.gemini/settings.json``, ``.github/lsp.json``) under an ownership record, never
a ``deployed_files`` claim. ``unmanaged_files`` judges them anyway, so the install
projects the files it would create or edit and hands them to the one unmanaged-files
collector (``policy_checks._check_unmanaged_files``) before any write.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from apm_cli.utils.paths import portable_relpath


def _project_relative(path: Path, project_root: Path) -> str | None:
    """The project-relative POSIX path of *path*, or ``None`` outside the root."""
    # Only the parent resolves: a symlinked config file stays at its own path.
    parent = portable_relpath(path.parent, project_root)
    if parent.startswith("/") or parent.startswith("..") or ":" in parent[:3]:
        return None
    return path.name if parent == "." else f"{parent}/{path.name}"


def _client_root_label(path: Path) -> str | None:
    """*path*'s absolute POSIX label when it sits under a configured client root."""
    import os

    from apm_cli.policy.unmanaged_scan import client_roots

    parent = Path(os.path.realpath(path.parent))
    for root in client_roots():
        if parent == root or root in parent.parents:
            return (parent / path.name).as_posix()
    return None


def mcp_config_files(
    runtimes: Iterable[str],
    *,
    project_root: Path,
    user_scope: bool,
    materialized_roots: Iterable[str] = (),
    outside_project: bool = False,
) -> tuple[str, ...]:
    """Project-relative MCP config files the install would create or edit for *runtimes*.

    A project-scope config in a directory that does not exist yet is skipped
    unless the install materializes that root (*materialized_roots*): those
    runtimes are opt-in and the install writes nothing there otherwise. With
    *outside_project*, a config the client keeps outside the project (a
    user-home file a project install also edits) is named by its absolute path.
    """
    from apm_cli.factory import ClientFactory

    found: dict[str, None] = {}
    materialized = {root.strip("/") for root in materialized_roots}
    for runtime in runtimes:
        try:
            client = ClientFactory.create_client(
                runtime, project_root=project_root, user_scope=user_scope
            )
            config_path = Path(client.peek_config_path())
        except (ValueError, OSError, TypeError):
            continue
        rel = _project_relative(config_path, project_root)
        if rel is None and user_scope:
            # A client root outside the scope root (CODEX_HOME): named by absolute path,
            # as unmanaged_files judges it (#6734, amendment 0.1.98).
            rel = _client_root_label(config_path)
        if rel is None and outside_project:
            rel = config_path.as_posix()
        if rel is None:
            continue
        if rel.startswith("/"):
            found[rel] = None
            continue
        top = rel.split("/", 1)[0]
        if (
            "/" in rel
            and not user_scope
            and top not in materialized
            and not (project_root / top).is_dir()
            and not getattr(client, "creates_config_dir", False)
        ):
            continue
        found[rel] = None
    return tuple(found)


def resolved_mcp_runtimes(*, project_root: Path, user_scope: bool, **targets: Any) -> list[str]:
    """The runtimes the MCP stage resolves from *targets*, resolved without writing."""
    from apm_cli.install.mcp.collision_preflight import _Silent
    from apm_cli.integration.mcp_integrator_install import resolve_mcp_targets

    return list(
        resolve_mcp_targets(
            **targets,
            project_root=project_root,
            user_scope=user_scope,
            logger=_Silent(),
            verbose=False,
            console=None,
            materialize=False,
        ).runtime_list()
        or []
    )


def writing_runtimes(runtimes: Iterable[str], mcp_deps: Iterable[Any], lockfile: Any) -> list[str]:
    """The *runtimes* the MCP writer reaches for *mcp_deps*, as it narrows them.

    A dependency's ``targets:`` narrows the run's runtimes through
    ``mcp_dependency_runtimes``. A runtime APM already owns servers in stays
    listed, as reconciliation may edit it.
    """
    from apm_cli.integration.mcp_integrator_install import mcp_dependency_runtimes

    active = list(runtimes)
    reached = {rt for dep in mcp_deps for rt in mcp_dependency_runtimes(dep, active)}
    owned = {
        runtime
        for runtime, servers in (getattr(lockfile, "mcp_target_servers", None) or {}).items()
        if servers
    }
    return [runtime for runtime in active if runtime in reached or runtime in owned]


def _materialized_roots(target_decision: Any, user_scope: bool) -> list[str]:
    """Target roots the MCP stage creates for *target_decision*, as it materializes them."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = getattr(target_decision, "canonical_targets", None)
    if user_scope or names is None:
        return []
    return [KNOWN_TARGETS[name].root_dir for name in names if name in KNOWN_TARGETS]


def projected_mcp_config_files(
    *,
    project_root: Path,
    user_scope: bool,
    mcp_deps: Iterable[Any] | None = None,
    lockfile: Any = None,
    **targets: Any,
) -> tuple[str, ...]:
    """MCP config files an install with these *targets* and *mcp_deps* would write."""
    runtimes = resolved_mcp_runtimes(project_root=project_root, user_scope=user_scope, **targets)
    if mcp_deps is not None:
        runtimes = writing_runtimes(runtimes, mcp_deps, lockfile)
    return mcp_config_files(
        runtimes,
        project_root=project_root,
        user_scope=user_scope,
        materialized_roots=_materialized_roots(targets.get("target_decision"), user_scope),
    )


def mcp_entry_writer(scope: Any, runtime: Any, exclude: Any, target_decision: Any) -> Any:
    """A callable listing the config files ``apm install --mcp`` would write."""
    from apm_cli.core.scope import get_deploy_root, is_user_scope

    return lambda: projected_mcp_config_files(
        project_root=get_deploy_root(scope),
        user_scope=is_user_scope(scope),
        runtime=runtime,
        exclude=exclude,
        apm_config=None,
        explicit_target=target_decision.value,
        target_decision=target_decision,
        scope=scope,
    )


def lsp_config_files(
    runtimes: Iterable[str], lsp_deps: list[Any], *, project_root: Path, user_scope: bool
) -> tuple[str, ...]:
    """Project-relative LSP config files the install writes *lsp_deps* to on *runtimes*.

    A runtime is written only when one of *lsp_deps* is expressible there, as
    ``LSPIntegrator.install`` skips the others.
    """
    from apm_cli.integration.lsp_integrator import LSPIntegrator

    found: dict[str, None] = {}
    for runtime in LSPIntegrator.supported_target_runtimes(list(runtimes)):
        if not LSPIntegrator.expressible_server_names(lsp_deps, runtime):
            continue
        rel = lsp_config_label(runtime, project_root, user_scope=user_scope)
        if rel is not None:
            found[rel] = None
    return tuple(found)


def lsp_config_label(runtime: str, project_root: Path, *, user_scope: bool) -> str | None:
    """The listed path of *runtime*'s LSP config, or ``None`` when the plan cannot name it."""
    from apm_cli.integration.lsp_integrator import LSPIntegrator

    path = LSPIntegrator.config_path(runtime, project_root, user_scope=user_scope)
    rel = _project_relative(path, project_root)
    if rel is None and user_scope:
        rel = _client_root_label(path)
    return rel


def _pipeline_lsp_config_files(ctx: Any) -> tuple[str, ...]:
    """LSP config files the services stage writes after the pipeline, as it prepares them."""
    from apm_cli.core.scope import get_modules_dir, is_user_scope
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.lsp.integration import (
        LspPreflight,
        lsp_target_config,
        prepare_lsp_integration,
    )
    from apm_cli.install.mcp.collision_preflight import _Silent
    from apm_cli.install.overlay_services import service_preflight_decision, team_service_runtime
    from apm_cli.install.template import effective_allow_map

    filters = getattr(ctx, "lsp_preflight", None)
    if not isinstance(filters, LspPreflight):
        return ()
    decision = service_preflight_decision(ctx)
    if decision is None:
        return ()
    user_scope = is_user_scope(ctx.scope)
    prepared = prepare_lsp_integration(
        apm_package=ctx.apm_package,
        apm_modules_path=get_modules_dir(ctx.scope),
        lock_path=get_lockfile_path(ctx.apm_dir),
        project_root=ctx.project_root,
        should_install=True,
        logger=_Silent(),
        existing_lock=getattr(ctx, "existing_lockfile", None),
        user_scope=user_scope,
        runtime=team_service_runtime(filters.runtime, ctx.target_decision, decision),
        exclude=filters.exclude,
        target_context=(lsp_target_config(ctx.apm_package), decision.value, ctx.scope),
        target_decision=decision,
        executable_context=(effective_allow_map(ctx), True),
        no_policy=ctx.no_policy,
        # A native plugin this run declares loads its servers itself (#4956).
        claude_native_keys=frozenset(getattr(ctx, "claude_native_keys", ())),
    )
    if not prepared.dependencies:
        return ()
    return lsp_config_files(
        prepared.target_runtimes or (),
        prepared.dependencies,
        project_root=ctx.project_root,
        user_scope=user_scope,
    )


def pipeline_config_files(ctx: Any) -> tuple[str, ...]:
    """MCP and LSP config files the install's services stage would write for *ctx*."""
    return _pipeline_mcp_config_files(ctx) + _pipeline_lsp_config_files(ctx)


def _pipeline_mcp_config_files(ctx: Any) -> tuple[str, ...]:
    """MCP config files the install pipeline's MCP stage would write for *ctx*."""
    from apm_cli.core.scope import is_user_scope
    from apm_cli.install.lsp.integration import lsp_target_config
    from apm_cli.install.overlay_services import service_preflight_decision, team_service_runtime

    if not ctx.preview_mcp_dependencies:
        return ()
    decision = service_preflight_decision(ctx)
    if decision is None:
        return ()
    filters = ctx.lsp_preflight
    raw = filters.runtime if filters else getattr(ctx, "runtime", None)
    return projected_mcp_config_files(
        project_root=ctx.project_root,
        user_scope=is_user_scope(ctx.scope),
        # The MCP write's own runtime filter (Copilot config_writes:224).
        runtime=team_service_runtime(raw, ctx.target_decision, decision),
        exclude=filters.exclude if filters else getattr(ctx, "exclude", None),
        apm_config=lsp_target_config(ctx.apm_package),
        explicit_target=decision.value,
        target_decision=decision,
        scope=ctx.scope,
        mcp_deps=ctx.preview_mcp_dependencies,
        lockfile=getattr(ctx, "existing_lockfile", None),
    )


def refuse_unmanaged_service_writes(
    ctx: Any,
    *,
    mcp_deps: list[Any],
    existing_lock: Any,
    prepared_lsp: Any,
    target_context: tuple[Any, Any, Any],
    dry_run: bool = False,
    runtime: str | None = None,
) -> None:
    """Judge ``unmanaged_files`` on a services-only install before it writes (#4956).

    An ``apm install`` with no package work skips the pipeline and its
    release gate, so the MCP and LSP config files the services stage is about
    to write are judged here as one projection, with the files already in the
    governed directories, under the policy of the root the install writes to.
    An install that writes no config file is not judged; *dry_run* previews
    the verdict without stopping. *runtime* is the service write's own filter
    (team_service_runtime), never the raw ``--runtime`` (Copilot
    service_integration:104).
    """
    from apm_cli.constants import InstallMode
    from apm_cli.core.scope import get_deploy_root, is_user_scope, manifest_root
    from apm_cli.install.commit_gate import judges_unmanaged_files, refuse_unmanaged_files
    from apm_cli.policy.install_preflight import enforced_entry_policy

    user_scope = is_user_scope(ctx.scope)
    policy = enforced_entry_policy(
        manifest_root(get_deploy_root(ctx.scope), user_scope=user_scope), no_policy=ctx.no_policy
    )
    if not judges_unmanaged_files(policy):
        return
    apm_config, target_decision, scope = target_context
    projected: tuple[str, ...] = ()
    if ctx.install_mode != InstallMode.APM and target_decision is not None:
        projected += projected_mcp_config_files(
            project_root=ctx.project_root,
            user_scope=user_scope,
            runtime=runtime,
            exclude=ctx.exclude,
            apm_config=apm_config,
            explicit_target=target_decision.value,
            target_decision=target_decision,
            scope=scope,
            mcp_deps=mcp_deps,
            lockfile=existing_lock,
        )
    if prepared_lsp.dependencies:
        projected += lsp_config_files(
            prepared_lsp.target_runtimes or (),
            prepared_lsp.dependencies,
            project_root=ctx.project_root,
            user_scope=user_scope,
        )
    if not projected:
        return  # no config write: the install changes nothing the gate governs
    # Warnings land on the logger's collector, which the post-install summary renders
    # once, with the MCP policy gate's, when no pipeline ran (#6587).
    refuse_unmanaged_files(
        ctx.logger,
        policy,
        ctx.project_root,
        existing_lock,
        dry_run=dry_run,
        projected_writes=projected,
    )


def preview_unmanaged_service_writes(ctx: Any, mcp_deps: list[Any]) -> None:
    """Preview, under ``--dry-run``, the verdict a services-only install would get (#4956).

    Only under a policy that judges ``unmanaged_files``, and only when MCP or
    LSP servers are declared or recorded: the MCP and LSP writes are prepared
    as the services stage does, silently and without writing, and each config
    file the gate would refuse is reported. A manifest whose targets or
    lockfile cannot be resolved is left to the real install to report.
    """
    from apm_cli.constants import InstallMode
    from apm_cli.core.scope import get_deploy_root, get_modules_dir, is_user_scope, manifest_root
    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.commit_gate import judges_unmanaged_files
    from apm_cli.install.lsp.integration import lsp_target_config, prepare_lsp_integration
    from apm_cli.install.mcp.collision_preflight import _Silent
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.install_preflight import enforced_entry_policy

    user_scope = is_user_scope(ctx.scope)
    policy_root = manifest_root(get_deploy_root(ctx.scope), user_scope=user_scope)
    if not judges_unmanaged_files(enforced_entry_policy(policy_root, no_policy=ctx.no_policy)):
        return
    try:
        package = APMPackage.from_apm_yml(ctx.manifest_path)
        lock_path = get_lockfile_path(ctx.apm_dir)
        existing_lock = LockFile.read(lock_path)
        declared = bool(mcp_deps or package.get_lsp_dependencies())
        recorded = existing_lock is not None and bool(
            existing_lock.mcp_servers or existing_lock.lsp_servers
        )
        if not (declared or recorded):
            return
        requested = resolve_package_target_decision(
            ctx.project_root,
            package=package,
            explicit_target=ctx.target or ctx.runtime,
            user_scope=user_scope,
        )
    except Exception:  # the real install reports an unreadable manifest, lock or target
        return
    from apm_cli.install.overlay_services import team_service_decision, team_service_runtime

    # The preview judges the service write's own projection and runtime filter.
    decision = team_service_decision(ctx, requested, package)
    runtime = team_service_runtime(ctx.runtime, requested, decision)
    apm_config = lsp_target_config(package)
    prepared_lsp = prepare_lsp_integration(
        apm_package=package,
        apm_modules_path=get_modules_dir(ctx.scope),
        lock_path=lock_path,
        project_root=ctx.project_root,
        should_install=ctx.install_mode is InstallMode.ALL,
        logger=_Silent(),
        existing_lock=existing_lock,
        user_scope=user_scope,
        runtime=runtime,
        exclude=ctx.exclude,
        target_context=(apm_config, decision.value, ctx.scope),
        target_decision=decision,
        no_policy=ctx.no_policy,
    )
    refuse_unmanaged_service_writes(
        ctx,
        mcp_deps=mcp_deps,
        existing_lock=existing_lock,
        prepared_lsp=prepared_lsp,
        target_context=(apm_config, decision, ctx.scope),
        dry_run=True,
        runtime=runtime,
    )
