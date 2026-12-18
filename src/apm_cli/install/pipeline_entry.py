"""Install entry routing owner (#4085).

Every package install and its ``--dry-run`` preview enter
``run_install_pipeline`` (through ``InstallService``). A preview runs the same
resolution, policy gate and commit gate, then stops before the first write;
:class:`PipelinePreview` carries what it resolved and decided to
``ProspectiveInstallPlan``, which renders it.
"""

from __future__ import annotations

import builtins
import contextlib
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apm_cli.deps.egress_route import EgressSurface, is_refused
from apm_cli.install.errors import AuthenticationError
from apm_cli.install.source_helpers import ref_update_operation_label
from apm_cli.models.dependency.reference import DependencyReference

if TYPE_CHECKING:
    from apm_cli.core.lifecycle_scripts import LifecycleEvent, LifecycleScriptRunner
    from apm_cli.install.request import InstallRequest
    from apm_cli.models.results import InstallResult


@dataclass(frozen=True)
class PipelinePreview:
    """What ``run_install_pipeline(dry_run=True)`` resolved and decided."""

    dependencies: tuple[DependencyReference, ...]
    resolved_dependencies: tuple[DependencyReference, ...]
    # The commit gate's merged direct + transitive MCP set; None when not collected.
    mcp_dependencies: tuple[Any, ...] | None
    errors: tuple[str, ...] = ()
    # Recorded root servers the named install keeps as recorded (#5555).
    mcp_kept_roots: frozenset[str] = frozenset()
    declaration_errors: tuple[str, ...] = ()
    # (marketplace, plugin) pairs the resolver resolved to a package (RA-036).
    resolved_marketplace_plugins: frozenset[tuple[str, str]] = frozenset()


def record_preview_resolution(ctx: Any, graph: Any) -> None:
    """Record ``--dry-run`` resolution gaps; stop where install would refuse."""
    from apm_cli.install.errors import PreviewIncomplete

    ctx.preview_errors.extend(graph.resolution_errors)
    ctx.preview_errors.extend(graph.dependency_tree.unavailable_subtrees)
    ctx.preview_declaration_errors.extend(graph.declaration_errors)
    if graph.circular_dependencies:
        ctx.preview_errors.append("Circular dependencies prevent a complete install preview")
    if graph.resolution_errors or graph.circular_dependencies:
        raise PreviewIncomplete()


@contextlib.contextmanager
def _preview_tool_state() -> Iterator[None]:
    """Child tools (gh credential lookups) keep their state in a throwaway dir.

    ``gh`` records state under ``$XDG_STATE_HOME`` on every call; a preview
    writes nothing under the user's home.
    """
    previous = os.environ.get("XDG_STATE_HOME")
    with tempfile.TemporaryDirectory(prefix="apm-preview-state-") as state:
        os.environ["XDG_STATE_HOME"] = state
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = previous


def pipeline_preview(run_pipeline: Any, logger: Any) -> PipelinePreview | None:
    """Return the install pipeline's ``--dry-run`` plan, or None when none was built.

    A source the preview cannot reach is reported as an incomplete preview,
    not a failure, so ``--dry-run`` keeps its exit code.
    """
    import click

    from apm_cli.config import config_creation_suppressed
    from apm_cli.install.errors import (
        AuthenticationError,
        FrozenInstallError,
        InstallFailureAlreadyRendered,
        PolicyViolationError,
    )
    from apm_cli.install.insecure_policy import InsecureDependencyPolicyError

    try:
        with config_creation_suppressed(), _preview_tool_state():
            result = run_pipeline()
    except (
        AuthenticationError,
        FrozenInstallError,
        InsecureDependencyPolicyError,
        InstallFailureAlreadyRendered,
        PolicyViolationError,
        click.UsageError,
    ):
        raise
    except Exception as exc:  # unreachable source, network, or resolver failure
        message = str(exc) or type(exc).__name__
        logger.verbose_detail(f"Dry-run resolution stopped: {message}")
        return PipelinePreview(
            dependencies=(), resolved_dependencies=(), mcp_dependencies=None, errors=(message,)
        )
    preview = getattr(result, "preview", None)
    return preview if isinstance(preview, PipelinePreview) else None


def preview_declared_policy(ctx: Any, plan: Any, logger: Any) -> None:
    """Preview org policy on the declared dependencies when no pipeline ran."""
    from apm_cli.policy.install_preflight import run_policy_preflight

    run_policy_preflight(
        project_root=ctx.project_root,
        apm_deps=list(plan.selected_apm_dependencies),
        mcp_deps=list(plan.selected_mcp_dependencies) or None,
        no_policy=ctx.no_policy,
        logger=logger,
        dry_run=True,
    )


def enforce_declared_policy(
    project_root: Any, apm_deps: list, mcp_deps: list | None, logger: Any, *, dry_run: bool
) -> None:
    """Apply org policy to declared dependencies when no install pipeline runs (#4458)."""
    from apm_cli.policy.install_preflight import run_policy_preflight

    run_policy_preflight(
        project_root=project_root,
        apm_deps=apm_deps,
        mcp_deps=mcp_deps,
        logger=logger,
        dry_run=dry_run,
    )


def enforce_explicit_policy_without_deps(
    project_root: Any, apm_package: Any, logger: Any, *, dry_run: bool = False
) -> None:
    """Route a named ``--policy`` source when no APM dependency gate runs (#1925).

    Without APM dependencies the install pipeline and its policy gate never
    run, so an unloadable explicit source would pass silently. This loads and
    routes it (failing closed) before any write.
    """
    from apm_cli.policy.explicit_source import explicit_source_needs_standalone_check

    if not explicit_source_needs_standalone_check(apm_package):
        return
    enforce_declared_policy(project_root, [], None, logger, dry_run=dry_run)


def install_pipeline_options(
    ctx: Any, outcome: Any, *, logger: Any, install_mcp: bool, lsp_preflight: Any
) -> dict[str, Any]:
    """The keyword options an install and its ``--dry-run`` preview pass the pipeline.

    The caller adds the frozen replay decision from ``InstallService.frozen_disposition``.
    """
    from apm_cli.install.service_integration import named_install

    return dict(
        # Post-install scripts fire after MCP/LSP reconciliation (#4319).
        post_install_after_services=True,
        force=ctx.force,
        parallel_downloads=ctx.parallel_downloads,
        logger=logger,
        scope=ctx.scope,
        auth_resolver=ctx.auth_resolver,
        target=ctx.target or ctx.runtime,
        allow_insecure=ctx.allow_insecure,
        allow_insecure_hosts=ctx.allow_insecure_hosts,
        marketplace_provenance=outcome.marketplace_provenance if ctx.packages and outcome else None,
        protocol_pref=ctx.protocol_pref,
        allow_protocol_fallback=ctx.allow_protocol_fallback,
        no_policy=ctx.no_policy,
        audit_override=ctx.audit_override,
        legacy_skill_paths=ctx.legacy_skill_paths,
        trust_transitive_mcp=ctx.trust_transitive_mcp,
        install_mcp=install_mcp,
        mcp_runtime=ctx.runtime,
        plan_callback=ctx.plan_callback,
        skill_subset=ctx.skill_subset,
        skill_subset_from_cli=ctx.skill_subset_from_cli,
        refresh=ctx.refresh,
        trust_bin=ctx.trust_bin,
        transaction=ctx.transaction,
        lsp_preflight=lsp_preflight,
        # The dry-run preview and the install judge the same MCP set (#5555).
        named_install=named_install(ctx),
    )


def preview_install(ctx: Any, *, run_gates: bool) -> InstallResult:
    """Stop ``--dry-run`` after the decisions an install makes before writing.

    The preview reuses this pipeline's resolution, policy gate and commit
    gate, so it reaches the install's own verdicts; the transaction rolls
    back the resolution staging.
    """
    from apm_cli.models.results import InstallDisposition, InstallResult

    from .commit_gate import check_before_deploy
    from .phases import policy_gate as _policy_gate_phase
    from .pipeline import _run_phase

    ctx.preview_errors.extend(message for _, message in ctx.transitive_failures)
    if run_gates:
        # The preview judges the same MCP set as the install (#5555).
        ctx.direct_mcp_deps = _policy_gate_phase.direct_mcp_policy_inputs(ctx)
        _run_phase("policy_gate", _policy_gate_phase, ctx)
        check_before_deploy(ctx)
    graph = ctx.dependency_graph
    return InstallResult(
        disposition=InstallDisposition.DRY_RUN,
        target_decision=ctx.target_decision,
        preview=PipelinePreview(
            dependencies=tuple(ctx.deps_to_install),
            resolved_dependencies=(
                tuple(graph.flattened_dependencies.get_installation_list())
                if graph is not None
                else tuple(ctx.deps_to_install)
            ),
            mcp_dependencies=ctx.preview_mcp_dependencies,
            mcp_kept_roots=ctx.preview_mcp_kept_roots,
            errors=tuple(ctx.preview_errors),
            declaration_errors=tuple(ctx.preview_declaration_errors),
            resolved_marketplace_plugins=frozenset(
                (row.get("discovered_via"), row.get("marketplace_plugin_name"))
                for row in (ctx.marketplace_provenance or {}).values()
            ),
        ),
    )


class InstallNotAvailableError(RuntimeError):
    """Raised when the APM dependency subsystem failed to import."""


def _build_script_runner(request: InstallRequest) -> LifecycleScriptRunner:
    """Build a :class:`LifecycleScriptRunner` from the request context."""
    from apm_cli.core.lifecycle_scripts import build_runner_from_context

    project_root = None
    pkg_path = getattr(request.apm_package, "package_path", None)
    if pkg_path is not None:
        project_root = str(pkg_path)

    return build_runner_from_context(
        logger=request.logger,
        verbose=request.verbose,
        project_root=project_root,
    )


def _build_event(event_name: str, request: InstallRequest) -> LifecycleEvent:
    """Build a :class:`LifecycleEvent` from the request."""
    from apm_cli.core.lifecycle_scripts import event_for_dependencies

    scope_name = "project"
    if request.scope is not None:
        scope_name = request.scope.value if hasattr(request.scope, "value") else str(request.scope)

    pkg_path = getattr(request.apm_package, "package_path", None)
    return event_for_dependencies(
        event_name,
        request.apm_package.get_apm_dependencies(),
        scope=scope_name,
        working_directory=str(pkg_path) if pkg_path is not None else None,
    )


def _preflight_auth_check(ctx, auth_resolver, verbose: bool) -> None:
    """Verify auth for every distinct (host, org) before write phases.

    Called only when ``update_refs`` is set, so we know the pipeline is
    about to overwrite ``apm.yml``, ``apm.lock.yaml``, and
    ``apm_modules/``.  A single ``git ls-remote`` per cluster catches
    stale tokens before any file is touched.

    For ADO clusters the probe runs through
    :meth:`AuthResolver.try_with_fallback` (``ADO_APM_PAT`` -> ``az`` bearer
    -> path-scoped ``git credential fill``) -- the same chain as the clone path. Without this,
    ``apm install -g`` (which skipped preflight) would succeed but
    ``apm install -g --update`` would fail on the same machine with the
    same creds. See #1212.

    For generic hosts, the probe uses the same transport the real clone
    would use, mirroring :meth:`TransportSelector.select`: SSH only when
    the dep carries an explicit ``ssh://`` scheme; otherwise HTTPS (token
    embedded when available, plain HTTPS for anonymous public deps).
    SSH failures are detected via :func:`is_ssh_auth_failure_signal`;
    HTTPS failures via :func:`apm_cli.core.auth_outcome.classify_auth_outcome`.

    Raises :class:`AuthenticationError` (with ``build_error_context``
    payload) on the first auth failure that survives the fallback.
    """
    import subprocess as _sp

    from ..core.auth_chain import AdoAuthChainExhaustedError, AuthAttemptLog
    from ..core.auth_outcome import AuthAttemptFailed, classify_auth_outcome
    from ..models.dependency.host_virtual import dependency_repository_owner
    from ..utils.git_env import redact_git_diagnostic
    from ..utils.github_host import (
        is_azure_devops_hostname,
        is_github_hostname,
        is_ssh_auth_failure_signal,
    )

    logger = getattr(ctx, "logger", None)

    def _trace(line: str) -> None:
        """Emit a verbose tracing line; best-effort, never raises."""
        if not verbose or logger is None:
            return
        with contextlib.suppress(Exception):
            logger.verbose_detail(line)

    if is_refused(EgressSurface.SOURCE_PROBE):
        return  # Registry-only mode sends no source-host probe; the proxy serves downloads.
    seen: builtins.set = builtins.set()
    for dep in ctx.deps_to_install:
        dep = dep.source_reference
        host = dep.host
        if not host or is_github_hostname(host):
            continue  # github.com uses API probe with unauth fallback
        org = dependency_repository_owner(dep)
        key = (host, dep.port, org)
        if key in seen:
            continue
        seen.add(key)

        dep_ctx = auth_resolver.resolve_for_dep(dep)

        from ..deps.github_downloader import GitHubPackageDownloader

        _dl = GitHubPackageDownloader(auth_resolver=auth_resolver)
        _dl.github_host = host
        is_generic = not is_github_hostname(host) and not is_azure_devops_hostname(host)

        # For generic hosts, mirror TransportSelector.select() when picking
        # the probe transport: SSH only when the dep carries an explicit
        # ssh:// scheme. Shorthand deps (no explicit scheme) default to
        # HTTPS regardless of token presence -- TransportSelector's default
        # is plain HTTPS without a token and authenticated HTTPS with one.
        # Forcing SSH on tokenless generic hosts would break anonymous
        # access to public Gitea/Forgejo deps that have neither an HTTPS
        # token nor a configured SSH key.
        _explicit_scheme = (getattr(dep, "explicit_scheme", None) or "").lower()
        _use_ssh = is_generic and _explicit_scheme == "ssh"

        probe_url = _dl._build_repo_url(
            dep.repo_url,
            use_ssh=_use_ssh,
            dep_ref=dep,
        )
        probe_env = auth_resolver.git_env_for_remote(
            dep_ctx,
            probe_url,
        )

        endpoint = dep_ctx.host_info.display_name
        host_display = endpoint if not org else f"{endpoint}/{org}"

        def _run_ls_remote(url, env):
            # auth-delegated: ADO probes run inside auth_resolver.try_with_fallback;
            # other hosts use the AuthResolver-built probe_env.
            try:
                from ..utils.git_env import git_remote_refs

                return git_remote_refs(
                    url,
                    timeout=30,
                    env=env,
                    options=("--heads", "--exit-code"),
                )
            except _sp.TimeoutExpired:
                return None  # network timeout sentinel; treated as non-auth

        chain_attempts = AuthAttemptLog()
        if dep.is_azure_devops() and not _use_ssh:

            def _ado_probe(_token, git_env, url=probe_url):
                run = _run_ls_remote(url, git_env)
                if run is None:
                    # A timeout is an outcome, not a success: the chain must
                    # not treat it as an accepted credential.
                    raise _sp.TimeoutExpired("git ls-remote", 30)
                if run.returncode != 0:
                    raise AuthAttemptFailed(result=run)
                return run

            try:
                result = auth_resolver.try_with_fallback(
                    host,
                    _ado_probe,
                    org=org,
                    port=dep.port,
                    path=dep.repo_url,
                    host_type=dep.host_type,
                    remote_url=probe_url,
                    attempts=chain_attempts,
                    verbose_callback=_trace if verbose else None,
                )
            except AuthAttemptFailed as failed:
                result = failed.result
            except _sp.TimeoutExpired:
                result = None
            except AdoAuthChainExhaustedError as exhausted:
                _trace(f"Preflight: {host_display} -- auth rejected")
                raise AuthenticationError(
                    f"Authentication failed for {host}",
                    diagnostic_context=(
                        f"\n    {exhausted}\n"
                        + auth_resolver.build_error_context(
                            host,
                            ref_update_operation_label(),
                            org=org,
                            dep_url=dep.repo_url,
                            attempts=exhausted.attempts,
                        )
                        + "\n\n    No files were modified."
                        + "\n    apm.yml, apm.lock.yaml, and apm_modules/ are unchanged."
                    ),
                ) from exhausted
        else:
            result = _run_ls_remote(probe_url, probe_env)

        if result is None:
            continue  # timeout fallthrough -- handled by the real phase

        if result.returncode != 0:
            stderr_text = result.stderr or ""
            if _use_ssh:
                # Generic SSH transport: check SSH-specific failure signals.
                if not is_ssh_auth_failure_signal(stderr_text):
                    continue  # non-auth SSH failure (network, unknown host key) -- defer
                _trace(f"Preflight: {host_display} -- SSH auth rejected")
                raise AuthenticationError(
                    f"SSH authentication failed for {host}",
                    diagnostic_context=(
                        f"    SSH authentication was rejected by {host_display}.\n"
                        f"    Ensure your SSH key is loaded in ssh-agent "
                        f"(ssh-add -l) and that the\n"
                        f"    public key is authorised on the server.\n\n"
                        f"    git output: {redact_git_diagnostic(stderr_text.strip())}\n\n"
                        f"    No files were modified.\n"
                        f"    apm.yml, apm.lock.yaml, and apm_modules/ are unchanged."
                    ),
                )
            else:
                if not classify_auth_outcome(
                    host_info=dep_ctx.host_info,
                    error=stderr_text,
                    credential_presented=bool(dep_ctx.token),
                ).is_auth_failure:
                    continue  # non-auth git failure (network, ref-not-found) -- defer
                _trace(f"Preflight: {host_display} -- auth rejected")
                _diag = auth_resolver.build_error_context(
                    host,
                    ref_update_operation_label(),
                    org=org,
                    dep_url=dep.repo_url,
                    attempts=chain_attempts if dep.is_azure_devops() else None,
                )
                raise AuthenticationError(
                    f"Authentication failed for {host}",
                    diagnostic_context=(
                        _diag
                        + "\n\n    No files were modified."
                        + "\n    apm.yml, apm.lock.yaml, and apm_modules/ are unchanged."
                    ),
                )
        else:
            _trace(f"Preflight: {host_display} -- accepted")
