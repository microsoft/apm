"""Orchestrator for the ``apm install --mcp`` code path.

Extracted from ``commands/install.py`` per the architecture-invariants
LOC budget. ``run_mcp_install`` composes the sibling MCP modules
(``args``, ``entry``, ``writer``, ``warnings``, ``registry``) into the
user-visible install flow:

    parse args -> build entry -> warn -> write apm.yml -> integrate
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import click

from apm_cli.core.scope import manifest_file

from ..errors import InstallFailureAlreadyRendered

if TYPE_CHECKING:
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import EffectiveTargetDecision

from .args import parse_env_pairs, parse_header_pairs
from .entry import build_mcp_entry
from .entry_integration import McpEntryCommand, McpEntryRequest
from .registry import registry_env_override
from .warnings import warn_shell_metachars, warn_ssrf_url
from .writer import add_mcp_to_apm_yml

# APM Dependencies (conditional import for graceful degradation).
# Mirrors the pattern in ``commands/install.py`` so the success/log
# behaviour around a missing optional dep is symmetric across the two
# code paths (package install vs. MCP install).
APM_DEPS_AVAILABLE = False
try:
    from ...deps.lockfile import (
        LockFile,
        LockfileConflictError,
        LockfileRefusal,
        get_lockfile_path,
        migrate_lockfile_if_needed,
    )
    from ...integration.mcp_integrator import MCPIntegrator

    APM_DEPS_AVAILABLE = True
except ImportError:
    pass


def manifest_label(manifest_path: Path) -> str:
    """Name *manifest_path* for CLI output: cwd-relative, else ``~``-relative (#4089)."""
    resolved = manifest_path.resolve()
    for base, prefix in ((Path.cwd(), ""), (Path.home(), "~/")):
        try:
            return prefix + resolved.relative_to(base.resolve()).as_posix()
        except ValueError:
            continue
    return manifest_path.as_posix()


def user_manifest_bootstrap_config(
    manifest_path: Path,
    supported_runtimes: list[str],
    target: str | Sequence[str] | None,
    runtime: str | Sequence[str] | None,
) -> dict | None:
    """Config for the user manifest ``apm install -g --mcp`` creates, if any.

    ``None`` when the user manifest already exists.

    An explicit ``--target`` / ``--runtime`` is recorded under ``targets:``
    through the manifest target declaration owner, so the new manifest never
    holds a token the reader rejects (#3870); a target with no ``targets:``
    spelling is refused here, before anything is written.
    """
    from ...core.project_name import resolve_bootstrap_project_name
    from ...models.manifest_bootstrap import bootstrap_config
    from ...models.manifest_targets import (
        IdeTargetError,
        TargetRewriteError,
        bootstrap_target_names,
    )

    if manifest_path.exists():
        return None
    config = bootstrap_config(resolve_bootstrap_project_name(Path.home().name))
    flag, requested = ("--target", target) if target is not None else ("--runtime", runtime)
    if requested is None:
        return config
    try:
        config["targets"] = list(bootstrap_target_names(supported_runtimes))
    except TargetRewriteError as exc:
        if exc.token is None:
            raise
        rendered = requested if isinstance(requested, str) else ",".join(requested)
        label = manifest_label(manifest_path)
        reason = (
            f"{exc}"
            if isinstance(exc, IdeTargetError)
            else f"target '{exc.token}' has no 'targets:' equivalent, so later "
            "'apm install -g' runs could not read the new manifest."
        )
        # An IDE is a refused value, not a usage mistake: exit 1 like every
        # other apm.yml writer (#3878).
        error = click.ClickException if isinstance(exc, IdeTargetError) else click.UsageError
        raise error(
            f"Cannot create {label} for {flag} {rendered}: {reason} Nothing was written. "
            f"Create {label} with just 'name:' and 'version:', then rerun; {flag} "
            f"{rendered} will apply to that install only."
        ) from None
    return config


def run_mcp_policy_preflight(
    *,
    policy_root: Path,
    mcp_name: str,
    transport: str | None,
    url: str | None,
    command_argv: Sequence[str] | None,
    no_policy: bool,
    logger,
    target_decision: EffectiveTargetDecision,
    registry: tuple[str | None, str | None] = (None, None),
    mcp_version: str | None = None,
    dev: bool = False,
    retained: bool = False,
) -> None:
    """Judge a direct MCP install through the commit gate before any persistent write.

    The pin rule judges the server as apm.yml will declare it; with *retained*
    (the user declined the replacement) that is the declarations already there.

    *registry* is the ``(url, source)`` pair from ``_resolve_registry_url``;
    the registry override is active so the transport check resolves a
    registry server against the same registry the install will query. A
    blocked server is refused exactly as ``apm install`` refuses it.
    *policy_root* is the scope manifest root (``$APM_HOME`` under ``-g``);
    org ``dependencies.require`` is judged against the APM dependencies its
    manifest declares (#5964).
    """
    registry_url, registry_source = registry
    from ...models.apm_package import APMPackage
    from ...models.dependency.mcp import MCPDependency
    from ...policy.install_preflight import PolicyBlockError
    from ...policy.mcp_version_pinning import mcp_policy_subjects
    from ..commit_gate import enforce_mcp_policy, mcp_gate_apm_deps, refuse_blocked_mcp

    resolved_transport = transport
    if resolved_transport is None:
        if command_argv:
            resolved_transport = "stdio"
        elif url:
            resolved_transport = "http"
    dependency = MCPDependency(
        name=mcp_name,
        transport=resolved_transport,
        registry=False if url or command_argv else None,
        url=url,
        version=mcp_version,
    )
    manifest_path = manifest_file(policy_root)
    manifest = APMPackage.from_apm_yml(manifest_path) if manifest_path.is_file() else None
    from ...deps.lockfile import LockFile, get_lockfile_path

    lock_path = get_lockfile_path(policy_root)
    lock = LockFile.read(lock_path) if manifest is not None and lock_path.is_file() else None
    try:
        with registry_env_override(
            registry_url,
            allow_http=registry_source == "flag",
            source=registry_source,
        ):
            # APM writes this server on every selected runtime, so it is always
            # a policy subject; target policy judges the selection itself.
            enforce_mcp_policy(
                # The pin rule judges this server as apm.yml will declare it (#6590).
                mcp_policy_subjects([dependency], manifest, brought={mcp_name})
                if retained
                else mcp_policy_subjects([dependency], manifest, adding=dependency, adding_dev=dev),
                require_deps=lambda: mcp_gate_apm_deps(manifest=manifest, lock=lock),
                brought_in_by=None,
                runtime=None,
                target_decision=None,
                user_scope=False,
                project_root=policy_root,
                no_policy=no_policy,
                logger=logger,
                dry_run=logger.dry_run,
                effective_target=target_decision.canonical_targets,
                effective_target_source=target_decision.source,
            )
    except PolicyBlockError as exc:
        refuse_blocked_mcp(logger, exc)


def _reconcile_mcp_entry(
    *,
    manifest_path: Path,
    command: McpEntryCommand,
    explicit_target: str | list[str] | None,
    target_decision: EffectiveTargetDecision | None,
) -> None:
    """Hand the added server to the install's MCP service stage (#4085).

    ``apm install`` reconciles every declared server through
    ``run_service_integrations``; the direct entry goes through the same stage,
    which installs only ``command.mcp_entry`` and records it in the lockfile.
    """
    from ...models.apm_package import APMPackage
    from ..service import InstallService
    from ..service_integration import run_service_integrations

    # Migrate before creating apm.lock.yaml so legacy state is not shadowed.
    migrate_lockfile_if_needed(command.project_root)
    lock_path = get_lockfile_path(command.project_root)
    existing_lock = LockFile.read(lock_path)
    run_service_integrations(
        command,
        apm_package=APMPackage.from_apm_yml(manifest_path),
        mcp_deps=[command.mcp_entry.dependency],
        lock_path=lock_path,
        existing_lock=existing_lock,
        old_mcp_servers=set(existing_lock.mcp_servers) if existing_lock else set(),
        old_mcp_configs=dict(existing_lock.mcp_configs) if existing_lock else {},
        old_mcp_provenance=dict(existing_lock.mcp_config_provenance) if existing_lock else {},
        old_mcp_target_servers=dict(existing_lock.mcp_target_servers) if existing_lock else {},
        old_mcp_target_servers_present=(
            existing_lock._mcp_target_servers_present if existing_lock else True
        ),
        diagnostics=None,
        explicit_target=explicit_target,
        target_decision=target_decision,
        frozen_disposition=InstallService.frozen_disposition(command),
    )


def _refuse_native_mcp_collision(
    dep,
    *,
    apm_dir: Path,
    scope: InstallScope | None,
    runtime: str | None,
    exclude: str | None,
    target: str | list[str] | None,
    target_decision: EffectiveTargetDecision | None,
    logger,
) -> None:
    """Refuse a self-defined server that collides with a native connection, before apm.yml (#4759).

    Runs the install's native collision projection (#4745) on the entry, so a
    refused ``--mcp`` install writes neither the manifest nor any target file.
    A lockfile or target set the projection cannot read is left to the MCP
    stage, which keeps the same comparison as its backstop.
    """
    from apm_cli.core.scope import is_user_scope

    from ...deps.lockfile import resolve_lockfile_path_for_read
    from ..errors import MCPNativeConflictError
    from .collision_preflight import refuse_projected_mcp_collisions

    try:
        refuse_projected_mcp_collisions(
            [dep],
            lockfile=LockFile.read(resolve_lockfile_path_for_read(apm_dir, read_only=True)),
            project_root=apm_dir,
            user_scope=is_user_scope(scope),
            logger=logger,
            runtime=runtime,
            exclude=exclude,
            apm_config=None,
            explicit_target=target,
            target_decision=target_decision,
            scope=scope,
        )
    except MCPNativeConflictError:
        raise
    except Exception as exc:
        logger.verbose_detail(f"MCP collision preflight deferred to install: {exc}")


def mcp_retry_args(
    mcp_version: str | None, target: str | Sequence[str] | None, scope: InstallScope
) -> tuple[str, ...]:
    """The flags a printed retry of ``install --mcp`` repeats: version, target, scope."""
    from apm_cli.core.scope import is_user_scope

    args: list[str] = []
    if mcp_version:
        args.extend(("--mcp-version", mcp_version))
    if target is not None:
        args.extend(("--target", target if isinstance(target, str) else ",".join(target)))
    if is_user_scope(scope):
        args.append("--global")
    return tuple(args)


def refuse_mcp_entry_manifest(manifest_path: Path, requested, scope) -> None:
    """The ``--mcp`` entry's refusals before it reads apm.yml, each a usage error.

    A dependency bucket that is not a list is a usage error here, exit 2 as in
    1.0.0, with the read owner's message (#7081, QL ruling 15:10); every other
    command reports the same refusal as an install failure. Then the
    out-of-team target (#6609).
    """
    from apm_cli.models.manifest_io import DependencyListShapeError, read_manifest_text

    if manifest_path.is_file():
        try:
            read_manifest_text(manifest_path)
        except DependencyListShapeError as exc:
            raise click.UsageError(str(exc)) from exc
    refuse_out_of_team_target(manifest_path, requested, scope)


def refuse_out_of_team_target(manifest_path: Path, requested, scope) -> None:
    """Refuse ``--mcp --target <h>`` for a harness outside the declared team (#6609).

    An MCP server for a personal harness has no overlay route (its config is a
    file whose entries merge), so the install stops before it writes anything
    and names how to share that harness with the team. Inferred and legacy
    runs, a project outside git, user scope and a team harness install as before.
    """
    from apm_cli.core.scope import is_user_scope

    if not requested or is_user_scope(scope) or not manifest_path.is_file():
        return
    from apm_cli.install.overlay_state import in_git_checkout

    if not in_git_checkout(manifest_path.parent):
        return  # outside git a project is legacy: every harness is the team's (#6608)
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    try:
        package = APMPackage.from_apm_yml(manifest_path, create_config=False)
    except Exception:
        return  # an unreadable apm.yml fails later with its own error
    split = manifest_split(manifest_path.parent, package, requested)
    if split.mode != "declared" or not split.outside:
        return
    from apm_cli.install.overlay_withhold import share_remedy

    raise click.UsageError(
        f"--target {', '.join(split.outside)} is not a team target of this project "
        f"(apm.yml targets: {', '.join(split.declared or ()) or 'none'}), and an MCP "
        f"server is not installed for a personal harness; nothing was written. "
        f"{share_remedy(split.outside[0])}."
    )


def run_mcp_install(  # noqa: PLR0913
    *,
    mcp_name: str,
    transport: str | None,
    url: str | None,
    env_pairs: Sequence[str] | None,
    header_pairs: Sequence[str] | None,
    mcp_version: str | None,
    command_argv: Sequence[str] | None,
    dev: bool,
    force: bool,
    runtime: str | None,
    exclude: str | None,
    logger,
    apm_dir: Path,
    scope: InstallScope | None,
    target: str | list[str] | None = None,
    target_decision: EffectiveTargetDecision | None = None,
    registry_url: str | None = None,
    registry_allow_http: bool = True,
    registry_source: str | None = None,
    initial_manifest_config: dict | None = None,
    retry_args: tuple[str, ...] = (),
    no_policy: bool = False,
) -> None:
    """Execute the --mcp install path. ``registry_url`` is the validated
    --registry value; the caller resolved precedence vs MCP_REGISTRY_URL.
    ``manifest_path`` is derived from ``apm_dir`` (``apm_dir / 'apm.yml'``)."""

    manifest_path = manifest_file(apm_dir)
    verbose = logger.verbose
    from ...models.dependency.mcp import MCPDependency

    env = parse_env_pairs(env_pairs)
    headers = parse_header_pairs(header_pairs)

    # Build entry (validates through MCPDependency).  Convert ValueError
    # to UsageError so the CLI exits 2 with the model wording.
    try:
        entry, is_self_defined = build_mcp_entry(
            mcp_name,
            transport=transport,
            url=url,
            env=env,
            headers=headers,
            version=mcp_version,
            command_argv=command_argv,
            registry_url=registry_url,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc))  # noqa: B904

    # F5 + F7 warnings -- do not block.  Source the stdio command from the
    # CLI input rather than the built ``entry``: ``entry`` is ``str`` for
    # bare-string registry shorthand and ``dict`` otherwise, so ``entry.get``
    # is unsafe.
    warn_ssrf_url(url, logger)
    stdio_command = command_argv[0] if command_argv else None
    warn_shell_metachars(env, logger, command=stdio_command)

    # Build MCPDependency for install.  ``entry`` may be a bare string.
    if isinstance(entry, str):
        dep = MCPDependency.from_string(entry)
    else:
        dep = MCPDependency.from_dict(entry)
    # Before apm.yml is written: the entry may not carry a removed <VAR> (#6297).
    from ..removed_placeholders import refuse_removed_placeholder_servers

    refuse_removed_placeholder_servers([dep], where="apm.yml", logger=logger)

    prevalidated_registry_servers = None
    if not is_self_defined:
        if not APM_DEPS_AVAILABLE:
            raise click.ClickException(
                f"MCP registry validation is unavailable for '{mcp_name}'. "
                "Install the package dependencies and retry; no state was changed"
            )
        with registry_env_override(
            registry_url,
            allow_http=registry_allow_http,
            source=registry_source,
        ):
            try:
                prevalidated_registry_servers = MCPIntegrator.prevalidate_registry_dependencies(
                    [dep],
                    registry_url=registry_url,
                    registry_source=registry_source,
                    verbose=verbose,
                    logger=logger,
                    retry_args=retry_args,
                )
            except Exception as exc:
                from ...registry.client import RegistryEgressRefusedError

                detail = str(exc)
                if isinstance(exc, RegistryEgressRefusedError) or detail.startswith(
                    "Could not reach MCP registry"
                ):
                    logger.error(f"{detail} No state was changed.")
                    raise InstallFailureAlreadyRendered(detail) from None
                if detail.startswith("Cannot install ") and "missing server" in detail:
                    raise InstallFailureAlreadyRendered(detail) from None
                logger.verbose_detail(f"MCP registry validation error: {detail}")
                raise click.ClickException(
                    f"MCP registry validation failed for '{mcp_name}'. Check the server "
                    "name and registry reachability/configuration, then retry; "
                    "no state was changed"
                ) from None

    if getattr(logger, "dry_run", False) is True:
        logger.dry_run_notice(
            f"would add MCP server '{mcp_name}' to {manifest_label(manifest_path)}"
        )
        return

    if APM_DEPS_AVAILABLE and is_self_defined:
        _refuse_native_mcp_collision(
            dep,
            apm_dir=apm_dir,
            scope=scope,
            runtime=runtime,
            exclude=exclude,
            target=target,
            target_decision=target_decision,
            logger=logger,
        )

    if initial_manifest_config is not None:
        from ...models.manifest_bootstrap import write_minimal_manifest

        apm_dir.mkdir(parents=True, exist_ok=True)
        write_minimal_manifest(initial_manifest_config, target_path=manifest_path)
        logger.success(f"Created {manifest_label(manifest_path)}")

    status, _diff = add_mcp_to_apm_yml(
        mcp_name,
        entry,
        dev=dev,
        force=force,
        manifest_path=manifest_path,
        logger=logger,
    )
    if status == "skipped":
        logger.progress(f"MCP server '{mcp_name}' already declared; checking integrations")
        # A declined replacement keeps the declarations on disk; judge those (#6590).
        from apm_cli.core.target_detection import EffectiveTargetDecision as _Decision

        run_mcp_policy_preflight(
            policy_root=apm_dir,
            mcp_name=mcp_name,
            transport=transport,
            url=url,
            command_argv=command_argv,
            no_policy=no_policy,
            logger=logger,
            target_decision=target_decision or _Decision(None, "mcp entry"),
            registry=(registry_url, registry_source),
            mcp_version=mcp_version,
            dev=dev,
            retained=True,
        )

    # Reconcile just this server through the install's MCP service stage, which
    # records it in the lockfile. ``registry_env_override`` exports
    # MCP_REGISTRY_URL for THIS call so MCPServerOperations() (constructed deep
    # inside MCPIntegrator.install) picks up the override; prior env restored.
    if APM_DEPS_AVAILABLE:
        if target is not None and logger:
            rendered_target = target if isinstance(target, str) else ", ".join(target)
            logger.verbose_detail(f"Target: {rendered_target}")
        with registry_env_override(
            registry_url,
            allow_http=registry_allow_http,
            source=registry_source,
        ):
            try:
                _reconcile_mcp_entry(
                    manifest_path=manifest_path,
                    command=McpEntryCommand(
                        project_root=apm_dir,
                        scope=scope,
                        logger=logger,
                        runtime=runtime,
                        exclude=exclude,
                        no_policy=no_policy,
                        verbose=verbose,
                        force=force,
                        mcp_entry=McpEntryRequest(dep, prevalidated_registry_servers),
                    ),
                    explicit_target=target,
                    target_decision=target_decision,
                )
            except InstallFailureAlreadyRendered:
                raise
            except LockfileConflictError as exc:
                # The conflict diagnostic names only the lockfile path and the
                # manual next step, so it carries no raw parser content.
                logger.error(str(exc))
                logger.error("MCP server written to apm.yml but tool integration failed.")
                raise click.ClickException(f"MCP integration failed for '{mcp_name}'") from exc
            except Exception as exc:
                refusal = exc if isinstance(exc, LockfileRefusal) else exc.__cause__
                if isinstance(refusal, LockfileRefusal):
                    logger.error(str(refusal))
                    logger.error("MCP server written to apm.yml but tool integration failed.")
                    raise click.ClickException(f"MCP integration failed for '{mcp_name}'") from exc
                # Keep the raw exception (which may contain internal paths,
                # credentials, or stack-trace fragments) at verbose level
                # only; surface a fixed actionable string to the user, then
                # fail with exit 1 so CI does not see a green run on a
                # partial-failure path (apm.yml mutated, integration didn't
                # complete).
                logger.verbose_detail(f"MCP integration error: {exc}")
                logger.error(
                    "MCP server written to apm.yml but tool integration "
                    "failed. Run with --verbose for details."
                )
                raise click.ClickException(f"MCP integration failed for '{mcp_name}'")  # noqa: B904

    if status == "skipped":
        logger.success(f"Verified MCP server '{mcp_name}' integration", symbol="check")
        return

    verb = "Replaced" if status == "replaced" else "Added"
    logger.success(f"{verb} MCP server '{mcp_name}'", symbol="check")
    if isinstance(entry, dict):
        chosen_transport = entry.get("transport") or "registry"
    else:
        chosen_transport = "registry"
    logger.tree_item(f"  transport: {chosen_transport}")
    logger.tree_item(f"  manifest: {manifest_label(manifest_path)}")
