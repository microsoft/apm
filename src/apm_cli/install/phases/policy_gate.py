"""Policy enforcement gate phase.

Runs AFTER ``resolve.run(ctx)`` (so ``ctx.deps_to_install`` is populated)
and BEFORE ``targets.run(ctx)`` (so denied deps never reach integration).

Discovery outcomes are the closed set
``policy.outcome_routing.POLICY_DISCOVERY_OUTCOMES``; the routing owner
decides how each is handled.

Target-aware compilation checks are NOT performed here -- they run
AFTER the targets phase when the effective target is known
(W2-target-aware).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from apm_cli.install.errors import PolicyViolationError

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


# Re-export for backward compatibility: prior to #832 this class was
# defined here, and external test/integration code imports it via
# ``from apm_cli.install.phases.policy_gate import PolicyViolationError``.
__all__ = [
    "PolicyViolationError",
    "direct_mcp_policy_brought",
    "direct_mcp_policy_inputs",
    "run",
]


def direct_mcp_policy_inputs(ctx: InstallContext, apm_package=None) -> list:
    """The root-manifest MCP servers this gate judges, for the install and its preview.

    A named install (``apm install <pkg>``) never writes a root-only server
    (``CurrentMcpConfigView.for_targeted_install``), so it judges only the root
    servers a resolved dependency also declares: those it writes root-first,
    as the project's own (#5555). Every other install judges the whole root
    manifest; see :func:`apm_cli.policy.mcp_version_pinning.root_mcp_policy_inputs`.
    """
    from apm_cli.policy.mcp_version_pinning import root_mcp_policy_inputs

    return root_mcp_policy_inputs(
        apm_package or ctx.apm_package, brought=direct_mcp_policy_brought(ctx)
    )


def direct_mcp_policy_brought(ctx: InstallContext) -> set[str] | None:
    """The root server names this install judges, or ``None`` for every root declaration."""
    entry = getattr(ctx, "mcp_entry", None)
    if entry is not None:  # apm.yml already holds the written entry
        return {entry.dependency.name}
    if not getattr(ctx, "named_install", False):
        return None
    graph = getattr(ctx, "dependency_graph", None)
    tree = getattr(graph, "dependency_tree", None)
    return {
        server.name
        for node in (tree.nodes.values() if tree is not None else ())
        if node.package is not None
        for server in node.package.get_mcp_dependencies()
    }


def _lockfile_as_gated_now(ctx: InstallContext, policy):
    """The previous lockfile, each executables decision as the gate makes it now (#7576).

    ``required-executable-untrusted`` judges trust, and an approval recorded
    since the last install (``apm approve``) is in effect for this install,
    which records it: the old row's parked status must not refuse it. The
    current decision comes from the staleness owner ``--frozen`` and
    ``audit --ci`` ask. Indeterminate answers keep the recorded rows, and so does a
    row the gate now denies or parks: integration retires its executables first, then
    the lock records the change (5055367148). A target selection audit cannot resolve
    keeps them too (5055367175).
    """
    lock = ctx.existing_lockfile
    if lock is None or not policy.executables.require:
        return lock
    import copy
    from dataclasses import replace

    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.core.scope import get_source_root, is_user_scope, scope_manifest_path
    from apm_cli.install.exec_gate import stale_exec_decisions
    from apm_cli.integration.targets import AuditTargetDisabledError
    from apm_cli.policy.ci_checks import resolve_audit_scope
    from apm_cli.security.executables import TRUST_DEPLOYED

    # The fast path's gate context carries neither field (5055367187).
    lockfile_path = getattr(ctx, "lockfile_path", None)
    lockfile_dir = lockfile_path.parent if lockfile_path else ctx.project_root
    source_root = lockfile_dir if ctx.scope is None else get_source_root(ctx.scope)
    try:
        # The targets --frozen and audit --ci judge with, so the owner answers alike (L1).
        _root, _user, targets = resolve_audit_scope(lockfile_dir, lock)
    except AuditTargetDisabledError:
        return lock
    stale, indeterminate = stale_exec_decisions(
        lock,
        getattr(ctx, "apm_modules_dir", None) or lockfile_dir / APM_MODULES_DIR,
        scope_manifest_path(source_root, user_scope=is_user_scope(ctx.scope)),
        policy_provider=lambda: policy,
        targets=list(targets),
    )
    now = {row.package: row for row in stale if row.current == TRUST_DEPLOYED}
    if indeterminate or not now:
        return lock
    view = copy.copy(lock)
    view.dependencies = {
        key: replace(dep, exec_status=row.current, exec_allowed_types=row.current_allowed)
        if (row := now.get(dep.get_unique_key())) is not None
        else dep
        for key, dep in lock.dependencies.items()
    }
    return view


def run(ctx: InstallContext) -> None:
    """Execute the policy-gate phase.

    On return ``ctx.policy_fetch`` holds the full
    :class:`~apm_cli.policy.discovery.PolicyFetchResult` and
    ``ctx.policy_enforcement_active`` indicates whether dep checks ran.
    """
    # ------------------------------------------------------------------
    # 0. Escape-hatch: --no-policy / APM_POLICY_DISABLE=1
    # ------------------------------------------------------------------
    if _is_policy_disabled(ctx):
        return

    # ------------------------------------------------------------------
    # 1. Discovery
    # ------------------------------------------------------------------
    fetch_result = _discover_with_chain(ctx)
    ctx.policy_fetch = fetch_result

    logger = ctx.logger
    source = fetch_result.source

    # ------------------------------------------------------------------
    # 2. Route outcome through the policy-outcome routing owner.
    # Logging + fail-closed gating live in one place
    # (``policy/outcome_routing.py``) so this phase and the
    # ``install --mcp`` / ``install --dry-run`` preflight stay aligned.
    # ------------------------------------------------------------------
    from apm_cli.policy.outcome_routing import route_discovery_outcome

    fetch_failure_default = _read_project_fetch_failure_default(ctx)

    policy = route_discovery_outcome(
        fetch_result,
        logger=logger,
        fetch_failure_default=fetch_failure_default,
        raise_blocking_errors=getattr(ctx, "dry_run", False) is not True,
    )

    # ------------------------------------------------------------------
    # 3. Enforcement gate (found / cached_stale paths only)
    # ------------------------------------------------------------------
    if policy is None:
        ctx.policy_enforcement_active = False
        return

    enforcement = policy.enforcement

    # enforcement: off -- nothing to do
    if enforcement == "off":
        if logger:
            logger.verbose_detail("Policy enforcement is off; dependency checks skipped")
        ctx.policy_enforcement_active = False
        return

    ctx.policy_enforcement_active = True

    # ------------------------------------------------------------------
    # 4. Run dependency policy checks
    # ------------------------------------------------------------------
    from apm_cli.policy.policy_checks import (
        MarketplaceOrigins,
        marketplace_resolution_origins,
        run_dependency_policy_checks,
    )

    mcp_deps = getattr(ctx, "direct_mcp_deps", None)

    # Pass manifest.includes only when we actually have an APMPackage --
    # leaving the kwarg unset preserves the legacy behaviour for callers
    # that have no manifest context (the seam treats "unset" as "skip
    # explicit-includes check").
    extra_kwargs = {}
    apm_package = getattr(ctx, "apm_package", None)
    if apm_package is not None:
        extra_kwargs["manifest_includes"] = getattr(apm_package, "includes", None)
        # Plumb the manifest registries: block so _check_registry_source
        # can distinguish "configured" from "unreachable". Without this,
        # any policy.registry_source.require name is falsely flagged as
        # unconfigured even when the user wired the registry correctly.
        registries_map = getattr(apm_package, "registries", None)
        if registries_map is not None:
            extra_kwargs["registries"] = registries_map

    from apm_cli.install.commit_gate import pipeline_require_deps, resolved_lockfile
    from apm_cli.policy.install_preflight import judges_require
    from apm_cli.policy.schema import DependencyPolicy

    require_deps = pipeline_require_deps(ctx) if judges_require(policy) else None

    gated_deps = _with_prefetch_denials(ctx)
    bundle_scan = scan_declared_bundles(ctx, gated_deps)
    audit_result = run_dependency_policy_checks(
        gated_deps,
        lockfile=_lockfile_as_gated_now(ctx, policy),
        policy=policy,
        mcp_deps=mcp_deps,
        root_mcp_deps=None if mcp_deps is None else direct_mcp_policy_inputs(ctx),
        effective_target=None,  # target-aware checks after targets phase
        fetch_outcome=fetch_result.outcome,
        fail_fast=(enforcement == "block"),
        direct_dep_keys={d.get_unique_key() for d in getattr(ctx, "all_apm_deps", []) or []},
        declared_refs=getattr(ctx, "declared_direct_refs", None) or None,
        # This install locks deps_to_install; a required one it adds is not absent.
        installing=True,
        # require judges the whole declared set, not only a named install's subtree.
        require_deps=require_deps,
        # max_depth judges the graph this install resolved, not the lockfile
        # it replaces (#4826); without a limit the check reads no rows.
        depth_lockfile=(
            resolved_lockfile(ctx)
            if policy.dependencies.max_depth < DependencyPolicy.max_depth
            else None
        ),
        # Root ``marketplaces:`` origins, and the catalog origins of locked
        # and freshly resolved marketplace deps, meet marketplace.allow (#2903).
        marketplace_origins=MarketplaceOrigins(
            getattr(apm_package, "marketplaces", None),
            marketplace_resolution_origins(
                ctx.existing_lockfile,
                keys=[d.get_unique_key() for d in ctx.deps_to_install],
                provenance=getattr(ctx, "marketplace_provenance", None),
            ),
        ),
        # A declared local bundle also meets deny by its package name (#7341).
        bundled_deps=bundle_scan.names,
        **extra_kwargs,
    )

    # ------------------------------------------------------------------
    # 5. Route violations through logger
    # ------------------------------------------------------------------
    # One violation per offending dependency / MCP server; the check
    # name is only the category (#3835).
    from apm_cli.policy.install_preflight import (
        emit_check_violations,
        emit_passed_check_warnings,
        fetch_attribution,
        render_dry_run_verdicts,
    )

    attribution = fetch_attribution(fetch_result)
    unreadable_blocks = _judge_unreadable_bundles(ctx, bundle_scan, policy)
    if getattr(ctx, "dry_run", False) is True:
        # --dry-run previews the same verdicts and never stops the preview.
        if not audit_result.passed and logger:
            render_dry_run_verdicts(logger, audit_result, enforcement, attribution)
        return

    if logger:
        emit_passed_check_warnings(
            logger, audit_result.checks, source=source, attribution=attribution
        )
    has_blocking = unreadable_blocks
    for check in audit_result.checks:
        if not check.passed:
            severity = "block" if enforcement == "block" else "warn"
            if logger:
                emit_check_violations(
                    logger, check, severity=severity, source=source, attribution=attribution
                )
            if severity == "block":
                has_blocking = True

    if has_blocking:
        raise PolicyViolationError(
            "Install blocked by org policy -- see violations above. Remove or replace "
            "the blocked dependencies in apm.yml (run 'apm policy status' to see the "
            "active policy), then re-run the install.",
            audit_result=audit_result,
            policy_source=source or "unknown",
        )
    if logger and getattr(ctx, "named_install", False):
        _note_required_not_installed(ctx, policy, require_deps)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _note_required_not_installed(ctx: InstallContext, policy, require_deps: list) -> None:
    """A named install passes a required package apm.yml declares but nothing installed
    yet; say so, so the pass is not silent (``apm audit --ci`` fails it)."""
    from apm_cli.core.remediation import REQUIRED_PACKAGE_UNLOCKED
    from apm_cli.policy.policy_checks import required_packages_not_installed

    for name in required_packages_not_installed(
        require_deps, ctx.deps_to_install, ctx.existing_lockfile, policy.dependencies
    ):
        ctx.logger.info(
            f"Required package {name} is declared but not installed. "
            f"{REQUIRED_PACKAGE_UNLOCKED.sentence()}"
        )


def _with_prefetch_denials(ctx: InstallContext) -> list:
    """The resolved dependencies plus any refused by identity before fetching.

    A positional install keeps only the denials inside its selection, the
    same filter its resolved dependencies got.
    """
    denied = getattr(ctx, "prefetch_policy_denials", None) or ()
    graph = getattr(ctx, "dependency_graph", None)
    if denied and graph is not None:
        # Only denials the surviving traversal still reaches: an edge a re-selection
        # discarded unseen (#6797 F1', Copilot range_selection:82) refuses nothing.
        tree = graph.dependency_tree
        denied = [d for d in denied if tree.get_node(d.get_unique_key()) is not None]
    if denied and getattr(ctx, "only_packages", None) and graph is not None:
        from apm_cli.install.package_selection import selected_subtree_dependencies

        denied = selected_subtree_dependencies(
            ctx.only_packages, graph.dependency_tree, list(denied)
        )
    if not denied:
        return ctx.deps_to_install
    deps = list(ctx.deps_to_install)
    seen = {dep.get_unique_key() for dep in deps}
    for dep in denied:
        if dep.get_unique_key() not in seen:
            seen.add(dep.get_unique_key())
            deps.append(dep)
    return deps


def _is_policy_disabled(ctx: InstallContext) -> bool:
    """Check escape hatches: ctx.no_policy flag and APM_POLICY_DISABLE env.

    A required admin policy file refuses both, on every route into this gate
    (``deps update`` included), with the one line that names the file.
    """
    from apm_cli.policy.admin_source import refuse_disabled_under_required_admin
    from apm_cli.policy.discovery import policy_disabled_by_env

    logger = ctx.logger
    no_policy = bool(getattr(ctx, "no_policy", False))
    refusal = refuse_disabled_under_required_admin(no_policy=no_policy)
    if refusal is not None:
        raise PolicyViolationError(refusal)

    if no_policy:
        if logger:
            logger.policy_disabled("--no-policy")
        return True

    if policy_disabled_by_env():
        if logger:
            logger.policy_disabled("APM_POLICY_DISABLE=1")
        return True

    return False


def _read_project_fetch_failure_default(ctx: InstallContext) -> str:
    """Resolve project-side ``policy.fetch_failure_default`` (closes #829).

    Reads from ctx attribute first (test-friendly override) then falls
    back to parsing the scope manifest. Default is ``"warn"``.
    """
    explicit = getattr(ctx, "policy_fetch_failure_default", None)
    if isinstance(explicit, str) and explicit in {"warn", "block"}:
        return explicit
    from apm_cli.policy.project_config import read_project_fetch_failure_default

    return read_project_fetch_failure_default(_policy_root(ctx))


def _policy_root(ctx: InstallContext):
    """Return the scope manifest root that policy settings and discovery read.

    At user scope this is ``$APM_HOME``, not the deploy root (HOME).
    """
    from apm_cli.core.scope import is_user_scope, manifest_root

    return manifest_root(ctx.project_root, user_scope=is_user_scope(getattr(ctx, "scope", None)))


def _discover_with_chain(ctx: InstallContext):
    """Run chain-aware discovery via the shared seam in ``discovery.py``.

    Delegates to :func:`~apm_cli.policy.discovery.discover_policy_with_chain`
    which walks the inheritance chain, merges effective policy, and persists
    the cache with real ``chain_refs``.
    """
    from apm_cli.policy.discovery import discover_policy_with_chain

    return discover_policy_with_chain(_policy_root(ctx))


class DeclaredBundleScan(NamedTuple):
    """The ``_local/<name>`` subjects of the local bundles a manifest declares, and
    the bundles whose name cannot be read (#7341)."""

    names: list
    unreadable: list[str]


def scan_declared_bundles(ctx: InstallContext, deps) -> DeclaredBundleScan:
    """Read the package name of each local bundle *deps* declare, from the manifest's
    own directory (``ctx.source_root``; ``--root`` moves only where files land)."""
    from apm_cli.core.scope import is_user_scope
    from apm_cli.install.bundle_admission import (
        BundleNameUnreadable,
        declared_bundle_name_subjects,
    )

    user_scope = is_user_scope(getattr(ctx, "scope", None))
    root = getattr(ctx, "source_root", None) or getattr(ctx, "project_root", None)
    scan = DeclaredBundleScan([], [])
    for dep in deps:
        try:
            scan.names.extend(
                declared_bundle_name_subjects(dep, source_root=root, user_scope=user_scope)
            )
        except BundleNameUnreadable as exc:
            scan.unreadable.append(str(exc))
    return scan


def _name_deny_in_force(policy) -> bool:
    return policy is not None and bool(policy.dependencies.effective_deny)


def _judge_unreadable_bundles(ctx: InstallContext, scan: DeclaredBundleScan, policy) -> bool:
    """A bundle whose name cannot be read while ``deny`` is in force: one line each, and
    True when a blocking policy refuses the install (it fails closed)."""
    if not scan.unreadable or not _name_deny_in_force(policy):
        return False
    blocking = policy.enforcement == "block" and getattr(ctx, "dry_run", False) is not True
    for reason in scan.unreadable:
        line = f"Policy: cannot determine the bundle's name for dependencies.deny: {reason}"
        if ctx.logger:
            if blocking:
                ctx.logger.error(line)
            else:
                ctx.logger.warning(f"{line}; its name was not checked")
    return blocking


def _bundle_name_denied(ctx: InstallContext, dep_ref, policy) -> bool:
    """A blocking policy's ``deny`` names the local bundle *dep_ref* declares, or cannot
    tell because the bundle's name cannot be read (#7341)."""
    if policy is None:
        return False
    from apm_cli.policy.matcher import dependency_policy_verdict

    scan = scan_declared_bundles(ctx, [dep_ref])
    if scan.unreadable and _name_deny_in_force(policy):
        return policy.enforcement == "block"
    return any(
        dependency_policy_verdict(name, policy.dependencies)[2] is not None for name in scan.names
    )


def _prefetch_policy_refusal(ctx: InstallContext):
    """Return ``refuse(dep_ref) -> bool``: a blocking org policy refuses by identity.

    The policy is read once, lazily, at the scope manifest root. A refused
    dependency is never contacted, cloned or cached; it is recorded on
    ``ctx.prefetch_policy_denials`` and the policy gate reports it.
    """
    from apm_cli.install.bundle_admission import use_run_policy
    from apm_cli.policy.install_preflight import (
        enforced_entry_policy,
        identity_policy_denial,
        prefetch_identity_policy,
    )

    state: dict = {}
    # A declared local bundle meets the path route's integrity decision under this policy.
    use_run_policy(lambda: enforced_entry_policy(_policy_root(ctx), no_policy=ctx.no_policy))

    from apm_cli.marketplace.catalog_policy import locked_catalog_denied

    def denied(dep_ref) -> bool:
        if "policy" not in state:
            state["policy"] = prefetch_identity_policy(_policy_root(ctx), no_policy=ctx.no_policy)
        if identity_policy_denial(dep_ref, state["policy"]) is not None:
            return True
        if _bundle_name_denied(ctx, dep_ref, state["policy"]):
            return True
        # A locked marketplace dependency whose catalog marketplace.allow refuses is
        # never cloned either (the gate names the rule).
        return locked_catalog_denied(ctx.existing_lockfile, dep_ref, state["policy"])

    def refuse(dep_ref) -> bool:
        if not denied(dep_ref):
            return False
        ctx.prefetch_policy_denials.append(dep_ref)
        return True

    def refused_keys(deps) -> set[str]:
        """Keys refused by identity: the recorded denials and any planned dependency
        the policy refuses, since a current one never reaches the fetch (#6321)."""
        return {d.get_unique_key() for d in (*ctx.prefetch_policy_denials, *deps) if denied(d)}

    refuse.denied = denied
    refuse.refused_keys = refused_keys
    return refuse


class PolicyGuardedResolver:
    """The resolver's reference lookups, never for an identity org policy refuses: a
    version-range pick or a literal-pin check lists no tags and runs no ls-remote on a
    denied origin; its download refuses it with the policy message (#6803)."""

    def __init__(self, resolver, refuse) -> None:
        self._resolver = resolver
        self._denied = refuse.denied

    def list_remote_refs(self, dep_ref, *args, **kwargs):
        if self._denied(dep_ref):
            return []
        return self._resolver.list_remote_refs(dep_ref, *args, **kwargs)

    def resolve_git_reference(self, dep_ref, *args, **kwargs):
        if self._denied(dep_ref):
            raise ValueError("org policy refuses this dependency before any contact")
        return self._resolver.resolve_git_reference(dep_ref, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._resolver, name)


def _drop_policy_refused_replacement_errors(ctx: InstallContext, dependency_graph) -> None:
    """A replacement whose selected source policy refused before fetch is no load failure.

    The policy gate reports the refusal with the violation wording.
    """
    for dep_ref in ctx.prefetch_policy_denials:
        errors = dependency_graph.dependency_tree.replacement_load_errors
        error = errors.get(dep_ref.get_unique_key())
        if error in dependency_graph.resolution_errors:
            dependency_graph.resolution_errors.remove(error)


def enforce_content_types(ctx: InstallContext, materialized) -> None:
    """Judge ``manifest.content_types`` on the package images integrate will deploy.

    Runs once every package is acquired and normalized, before any deploy
    write, so a blocking policy refuses the install with nothing deployed and
    the lockfile untouched (``PolicyViolationError`` refuses the commit);
    ``warn`` reports and continues.
    """
    fetch = getattr(ctx, "policy_fetch", None)
    policy = getattr(fetch, "policy", None)
    if (
        not getattr(ctx, "policy_enforcement_active", False)
        or policy is None
        or policy.manifest.content_types is None
        or getattr(ctx, "dry_run", False) is True
    ):
        return
    from apm_cli.policy.content_types_check import check_content_types
    from apm_cli.policy.install_preflight import emit_check_violations, fetch_attribution
    from apm_cli.policy.models import CIAuditResult

    # A package with no targets materializes without package_info and deploys nothing.
    roots = {
        source.dep_key: (Path(materialization.package_info.install_path),)
        for source, materialization in materialized
        if materialization.package_info is not None
    }
    check = check_content_types(roots, policy.manifest)
    if check.passed:
        return
    severity = "block" if policy.enforcement == "block" else "warn"
    if ctx.logger:
        emit_check_violations(
            ctx.logger,
            check,
            severity=severity,
            source=fetch.source,
            attribution=fetch_attribution(fetch),
        )
    if severity == "block":
        raise PolicyViolationError(
            "Install blocked by org policy manifest.content_types -- see violations above. "
            "Remove the packages that ship those content types from apm.yml (run "
            "'apm policy status' to see the active policy), then re-run the install.",
            audit_result=CIAuditResult(checks=[check]),
            policy_source=fetch.source or "unknown",
        )
