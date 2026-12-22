"""Install entry routing owner (#4085).

Every package install and its ``--dry-run`` preview enter
``run_install_pipeline`` (through ``InstallService``). A preview runs the same
resolution, policy gate and commit gate, then stops before the first write;
:class:`PipelinePreview` carries what it resolved and decided to
``ProspectiveInstallPlan``, which renders it.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apm_cli.models.dependency.reference import DependencyReference

if TYPE_CHECKING:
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
    # Merged hook entries the install would retire (#5541): HookRetirementPreview.
    hook_retirements: Any = None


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
        DirectDependencyError,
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
        DirectDependencyError,
        FrozenInstallError,
        InsecureDependencyPolicyError,
        InstallFailureAlreadyRendered,
        PolicyViolationError,
        click.UsageError,
    ):
        raise
    except Exception as exc:  # unreachable source, network, or resolver failure
        from apm_cli.install.bundle_route import declared_preflight_refusal

        cause = declared_preflight_refusal(exc)
        if cause is not None:  # a refusal the install raises, not an incomplete preview
            logger.warning(f"Would fail: {cause}")
            return None
        message = str(exc) or type(exc).__name__
        logger.verbose_detail(f"Dry-run resolution stopped: {message}")
        return PipelinePreview(
            dependencies=(), resolved_dependencies=(), mcp_dependencies=None, errors=(message,)
        )
    preview = getattr(result, "preview", None)
    return preview if isinstance(preview, PipelinePreview) else None


def verified_marketplace_sources(ctx: Any) -> dict[tuple[str, str], DependencyReference]:
    """The verified source each ``(marketplace, package)`` declaration resolved to (#6321).

    A resolved dependency carries the label the lockfile phase records for it:
    this resolution's provenance, else its lock row's. The lockfile owner's
    association rule indexes them; a label two resolved sources share is
    ambiguous and proves neither, so it maps to nothing.
    """
    from apm_cli.deps.lockfile import index_marketplace_labels

    graph = getattr(ctx, "dependency_graph", None)
    resolved = (
        graph.flattened_dependencies.get_installation_list()
        if graph is not None
        else ctx.deps_to_install
    )
    by_key = {dep.get_unique_key(): dep for dep in resolved}
    labels: dict[str, tuple[Any, Any]] = {}
    lock = getattr(ctx, "existing_lockfile", None)
    for key, row in getattr(lock, "dependencies", {}).items():
        labels[key] = (row.discovered_via, row.marketplace_plugin_name)
    for key, prov in (getattr(ctx, "marketplace_provenance", None) or {}).items():
        labels[key] = (prov.get("discovered_via"), prov.get("marketplace_plugin_name"))
    sources = index_marketplace_labels(
        (label, by_key[key]) for key, label in labels.items() if key in by_key
    )
    return {pair: dep for pair, dep in sources.items() if dep is not None}


def declared_policy_subjects(
    project_root: Any,
    apm_deps: list,
    verified_sources: Any = None,
) -> Any:
    """The declared dependencies, with the graph ``require`` is judged against.

    No pipeline ran, so nothing was resolved: the lock the declared roots reach is
    the graph (#5991). It is built only when a policy judges ``require`` (#6018).
    ``dependencies.allow`` and ``deny`` judge a marketplace declaration as the
    verified source it resolved to, as install does, when *verified_sources*
    holds one (#6321).
    """
    from apm_cli.policy.install_preflight import RequiredGraphSubjects

    def graph() -> list[Any]:
        from pathlib import Path

        from apm_cli.constants import APM_MODULES_DIR
        from apm_cli.deps.lockfile import LockFile, get_lockfile_path
        from apm_cli.policy.required_graph import LockEvidence, required_presence_graph

        lock_path = get_lockfile_path(project_root)
        lock = LockFile.read(lock_path) if apm_deps and lock_path.is_file() else None
        evidence = LockEvidence(Path(project_root) / APM_MODULES_DIR)
        return required_presence_graph(apm_deps, lock=lock, evidence=evidence)

    from apm_cli.deps.lockfile_support import policy_source

    verified = verified_sources or {}
    sources = tuple(policy_source(dep, verified) for dep in apm_deps)
    # Only allow/deny judge the verified source; the pin and require checks
    # keep judging the authored declarations.
    changed = any(source is not dep for source, dep in zip(sources, apm_deps, strict=True))
    return RequiredGraphSubjects(tuple(apm_deps), graph, sources if changed else None)


def preview_declared_policy(ctx: Any, plan: Any, logger: Any, apm_package: Any) -> None:
    """Preview org policy on the declared dependencies of *apm_package* when no pipeline ran."""
    from apm_cli.core.scope import is_user_scope, manifest_root
    from apm_cli.policy.install_preflight import run_policy_preflight
    from apm_cli.policy.mcp_version_pinning import mcp_policy_subjects

    selected = list(plan.selected_mcp_dependencies)
    run_policy_preflight(
        # The real run's policy root: -g reads the user source at $APM_HOME (#3703).
        project_root=manifest_root(ctx.project_root, user_scope=is_user_scope(ctx.scope)),
        apm_deps=declared_policy_subjects(ctx.project_root, list(plan.selected_apm_dependencies)),
        mcp_deps=mcp_policy_subjects(selected, apm_package) if selected else None,
        no_policy=ctx.no_policy,
        logger=logger,
        dry_run=True,
    )
    from apm_cli.install.config_writes import preview_unmanaged_service_writes

    # The services stage then writes without a pipeline gate (#4956).
    preview_unmanaged_service_writes(ctx, list(plan.selected_mcp_dependencies))


def enforce_declared_policy(
    project_root: Any,
    apm_deps: list,
    mcp_deps: Any,
    logger: Any,
    *,
    dry_run: bool,
    verified_sources: Any = None,
    no_policy: bool = False,
) -> None:
    """Apply org policy to declared dependencies when no install pipeline runs (#4458).

    *mcp_deps* is an ``McpPolicySubjects`` (servers with their root declarations) or ``None``.
    """
    from apm_cli.policy.install_preflight import run_policy_preflight

    run_policy_preflight(
        project_root=project_root,
        apm_deps=declared_policy_subjects(project_root, apm_deps, verified_sources),
        mcp_deps=mcp_deps,
        logger=logger,
        dry_run=dry_run,
        no_policy=no_policy,
    )


def enforce_explicit_policy_without_deps(
    project_root: Any,
    apm_package: Any,
    logger: Any,
    *,
    dry_run: bool = False,
    no_policy: bool = False,
) -> None:
    """Route a named ``--policy`` source when no APM dependency gate runs (#1925).

    Without APM dependencies the install pipeline and its policy gate never
    run, so an unloadable explicit source would pass silently. This loads and
    routes it (failing closed) before any write. An authorized ``--no-policy``
    is forwarded so the preflight honours it (a required admin file refuses it
    at command entry).
    """
    from apm_cli.policy.explicit_source import explicit_source_needs_standalone_check

    if not explicit_source_needs_standalone_check(apm_package, project_root):
        return
    enforce_declared_policy(project_root, [], None, logger, dry_run=dry_run, no_policy=no_policy)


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


def _preview_native_refusal(ctx: Any) -> None:
    """Name the refusal the native declaration would raise, as ``[!] Would fail:``; the
    preview keeps its exit code, as for a policy block (#7186)."""
    from apm_cli.claude_plugins.registrar import preview_native_refusal

    cause = preview_native_refusal(
        scope=ctx.scope,
        deploy_root=ctx.project_root,
        lockfile=ctx.existing_lockfile,
        keys={dep.get_unique_key() for dep in ctx.deps_to_install},
    )
    if cause is not None and ctx.logger is not None:
        ctx.logger.warning(f"Would fail: {cause}")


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
    from .team_split import announce_preview_uninferred

    announce_preview_uninferred(ctx)  # a preview cannot run git to infer the team
    if run_gates:
        # The preview judges the same MCP set as the install (#5555).
        ctx.direct_mcp_deps = _policy_gate_phase.direct_mcp_policy_inputs(ctx)
        _run_phase("policy_gate", _policy_gate_phase, ctx)
        check_before_deploy(ctx)
        _preview_native_refusal(ctx)
    from .hook_retirement_preview import preview_hook_retirements

    hook_retirements = preview_hook_retirements(ctx) if run_gates else None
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
            hook_retirements=hook_retirements,
        ),
    )
