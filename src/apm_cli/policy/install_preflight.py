"""Pre-install policy enforcement for non-pipeline command sites.

Shared helper used by:
- ``install --mcp`` branch (W2-mcp-preflight)
- ``install <pkg>`` rollback (W2-pkg-rollback) -- imports this helper
- ``install --dry-run`` preflight (W2-dry-run) -- same helper, read-only mode

When ``install/phases/policy_gate.py`` lands (W2-gate-phase), it should
delegate to :func:`run_policy_preflight` for discovery + outcome logic
rather than duplicate it.  The gate phase adds pipeline-specific wiring
(writing ``ctx.policy_fetch``, ``ctx.policy_enforcement_active``).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# #832: Canonical exception type lives in ``apm_cli.install.errors``.
# ``PolicyBlockError`` remains as an alias re-exported below so external
# call sites that imported it from this module keep working.
from apm_cli.install.errors import PolicyViolationError

from .discovery import PolicyFetchResult, discover_policy_with_chain
from .models import LocalBundleSubjects
from .outcome_routing import route_discovery_outcome
from .policy_checks import run_dependency_deny_check, run_dependency_policy_checks

# Deprecated alias kept for backward compatibility (#832).  New code
# should ``raise``/``except`` :class:`PolicyViolationError` directly.
PolicyBlockError = PolicyViolationError


# Maximum lines to emit per severity bucket in dry-run preview.
# Overflow is collapsed into a single tail line pointing to ``apm audit``.
_DRY_RUN_PREVIEW_LIMIT = 5


@dataclass(frozen=True)
class DenyOnlySubjects:
    """Packages judged with the declared ones against ``dependencies.deny`` alone."""

    deps: tuple[Any, ...]


@dataclass(frozen=True)
class RequireOnlySubjects:
    """APM dependencies an MCP gate judges against ``dependencies.require`` alone (#5964).

    *graph* builds them on demand, only under a policy that requires something (#6018).
    """

    graph: Callable[[], Iterable[Any]]


@dataclass(frozen=True)
class RequiredGraphSubjects:
    """Declared APM dependencies every check judges, plus the resolved graph that
    ``dependencies.require`` alone is judged against (#5991).

    *graph* builds that graph on demand: the preflight calls it only under an
    enforced policy that requires something, so other runs read no lock (#6018).
    """

    deps: tuple[Any, ...]
    graph: Callable[[], Iterable[Any]]
    # The identities ``dependencies.allow``/``deny`` judge, when they differ
    # from *deps*: a marketplace declaration's verified source (#6321).
    sources: tuple[Any, ...] | None = None


def judges_require(policy: Any) -> bool:
    """Whether *policy* has a check that reads the required graph.

    Without one, no install entry builds the graph: no lock read, no walk (#6018).
    """
    return bool(policy.dependencies.effective_require or policy.executables.require)


def _subject_reasons(check, origins, chain) -> list[tuple]:
    """*check*'s violation subjects with multi-level attribution suffixes (#8109).

    Subjects follow detail order, so subject *i* takes detail *i*'s suffix;
    a check-level suffix (no detail index) names the source on every subject
    that has none of its own. Without *origins*/*chain*, or for a
    single-level chain, reasons are unchanged.
    """
    from .attribution import text_attribution_suffixes

    suffixes = text_attribution_suffixes(check, origins, chain)
    subjects = check.violation_subjects()
    if suffixes and not getattr(check, "subjects", ()):
        # One synthesized subject stands for every detail: name each source
        # once, never just the first detail's.
        every = "".join(
            dict.fromkeys(
                suffixes[index] for index in sorted(suffixes, key=lambda i: -1 if i is None else i)
            )
        )
        return [(subject, subject.reason + every) for subject in subjects]
    return [
        (subject, subject.reason + suffixes.get(index, suffixes.get(None, "")))
        for index, subject in enumerate(subjects)
    ]


def fetch_attribution(fetch_result) -> tuple:
    """The ``(origins, chain)`` pair text attribution joins, from a discovery.

    ``chain_sources`` is already credential-redacted, root first; a missing
    fetch or unproven origins yields ``(None, ())`` and no suffix is named.
    """
    if fetch_result is None:
        return None, ()
    return getattr(fetch_result, "rule_origins", None), tuple(
        getattr(fetch_result, "chain_sources", None) or ()
    )


def emit_check_violations(
    logger, check, *, severity: str, source: str | None, attribution: tuple = (None, ())
) -> None:
    """Report one ``policy_violation`` per subject of *check*.

    Shared by the install pipeline gate and this preflight so both name the
    offending dependency or MCP server and pick the same remediation hint;
    the check name is only the category the hint cites. :meth:`CheckResult.violation_subjects` owns the
    check-to-subject projection. *attribution* is the discovery's
    ``(rule_origins, chain_sources)`` (:func:`fetch_attribution`); under a
    multi-level chain each reason names the policy that authored its rule.
    """
    for subject, reason in _subject_reasons(check, *attribution):
        logger.policy_violation(
            dep_ref=subject.ref,
            reason=reason,
            severity=severity,
            source=source,
            remedy=subject.remedy,
            declared_by=subject.declared_by,
            rule=check.name,
        )


def emit_passed_check_warnings(
    logger, checks, *, source: str | None, attribution: tuple = (None, ())
) -> None:
    """Report the subjects of passing checks that carry warnings (#5070).

    ``mcp.self_defined: warn`` and project-wins version pins pass with
    subjects; every install entry reports them as warnings, as the pipeline
    gate does, so warn mode never reads like ``allow``.
    """
    for check in checks:
        if check.passed and check.details:
            emit_check_violations(
                logger, check, severity="warn", source=source, attribution=attribution
            )


_DRY_RUN_VERDICTS_MEMO = "dry-run-policy-verdicts"
_REFUSED = "\0refused"  # never a rendered line: every line is printable text


def dry_run_refused() -> bool:
    """Whether this dry run rendered a block-mode verdict, so the real run is refused.

    A refused install writes nothing, so a preview that names a write reads this
    instead of judging policy again (#7353).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    shown = invocation_memo(_DRY_RUN_VERDICTS_MEMO)
    return bool(shown and shown.get(_REFUSED))


def record_dry_run_refusal(logger, line: str) -> None:
    """Print a dry run's block verdict *line* once and record that the real run is refused.

    Every gate that previews a refusal goes through here, so :func:`dry_run_refused`
    sees each one and the summary never promises an install the real run refuses (#7426).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    shown = invocation_memo(_DRY_RUN_VERDICTS_MEMO)
    if shown is not None:
        shown[_REFUSED] = True
        if line in shown:
            return
        shown[line] = True
    logger.warning(line)


def preview_transitive_refusals(logger, names) -> None:
    """Preview the transitive MCP servers ``mcp.trust_transitive: false`` refuses."""
    for name in names:
        record_dry_run_refusal(
            logger,
            f"Would be blocked by policy: {name} -- transitive server not in "
            "mcp.allow (mcp.trust_transitive: false)",
        )


def render_dry_run_verdicts(
    logger, audit_result, enforcement: str, attribution: tuple = (None, ())
) -> None:
    """Render failed checks as a capped ``--dry-run`` preview per severity.

    A preview judges the same server at more than one gate (the policy gate and
    the merged-MCP check before deploy); each verdict line prints once per
    command (#7353).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    shown = invocation_memo(_DRY_RUN_VERDICTS_MEMO)

    def warn_once(line: str) -> None:
        if shown is not None:
            if line in shown:
                return
            shown[line] = True
        logger.warning(line)

    block_lines: list[tuple[str, str]] = []
    warn_lines: list[tuple[str, str]] = []
    for check in audit_result.failed_checks:
        # #832: a failed check without subjects still yields one entry
        # (keyed by its name), so it is never silently omitted.
        for subject, reason in _subject_reasons(check, *attribution):
            line = (subject.ref, reason)
            if enforcement == "block":
                block_lines.append(line)
            else:
                warn_lines.append(line)
    for dep_ref, detail in block_lines[:_DRY_RUN_PREVIEW_LIMIT]:
        record_dry_run_refusal(logger, f"Would be blocked by policy: {dep_ref} -- {detail}")
    overflow = len(block_lines) - _DRY_RUN_PREVIEW_LIMIT
    if overflow > 0:
        record_dry_run_refusal(
            logger,
            f"... and {overflow} more would be blocked by policy. Run `apm audit` for full report.",
        )

    for dep_ref, detail in warn_lines[:_DRY_RUN_PREVIEW_LIMIT]:
        warn_once(f"Policy warning: {dep_ref} -- {detail}")
    overflow = len(warn_lines) - _DRY_RUN_PREVIEW_LIMIT
    if overflow > 0:
        warn_once(f"... and {overflow} more policy warnings. Run `apm audit` for full report.")


def run_policy_preflight(
    *,
    project_root: Path,
    apm_deps: Iterable | RequireOnlySubjects | RequiredGraphSubjects,
    mcp_deps=None,
    mcp_brought_in_by: Mapping[str, str] | None = None,
    no_policy: bool = False,
    logger,
    dry_run: bool = False,
    registries: dict[str, str] | None = None,
    effective_target: tuple[str, ...] | None = None,
    effective_target_source: str = "effective target",
    fetch_result: PolicyFetchResult | None = None,
    bundled_deps: Iterable | DenyOnlySubjects | LocalBundleSubjects = (),
) -> tuple[PolicyFetchResult | None, bool]:
    """Discover + enforce policy for a non-pipeline command site.

    Parameters
    ----------
    project_root:
        Project root directory (for policy discovery via git remote).
    apm_deps:
        Iterable of ``DependencyReference``: the APM dependencies the
        caller declared or resolved. Required: ``dependencies.require``
        is judged against it, so a caller with nothing declared passes
        an empty list (#5964). A :class:`RequireOnlySubjects` (an MCP
        gate) is judged against ``dependencies.require`` alone: the allow,
        deny and pin checks see no APM packages.
    mcp_deps:
        Iterable of ``MCPDependency``, or ``None`` to skip MCP checks. A
        :class:`~apm_cli.policy.mcp_version_pinning.McpPolicySubjects` also
        carries the root declarations ``mcp.require_pinned_version`` judges.
    mcp_brought_in_by:
        Transitive MCP server name -> direct apm.yml dependency key that
        brings it in (``CurrentMcpConfigView.brought_in_by``), so removal
        hints name an entry the user can remove.
    effective_target:
        ``EffectiveTargetDecision.canonical_targets`` of the resolved target
        selection, for compilation-target policy.
    effective_target_source:
        Where that selection came from, named in violation details.
    registries:
        The merged registry name -> URL map. ``None`` resolves the project's
        effective registries (apm.yml plus ``apm config``) when the policy
        requires a registry, so no caller is judged against none (#5779).
    fetch_result:
        A discovery the caller already holds, so one install discovers once.
    bundled_deps:
        Packages a pack ships without an apm.yml entry here; checked
        against ``dependencies.deny`` only. A local bundle's
        :class:`~apm_cli.policy.models.LocalBundleSubjects` also meets
        ``dependencies.allow`` through its recorded packages (#4646). A
        :class:`DenyOnlySubjects` judges *apm_deps* and its packages against
        ``dependencies.deny`` alone (``apm pack``): no other check runs.
    no_policy:
        CLI ``--no-policy`` flag value.
    logger:
        An :class:`InstallLogger` (or any object exposing
        ``policy_disabled``, ``policy_resolved``, ``policy_violation``,
        ``warning``).
    dry_run:
        When ``True``, run discovery and checks but emit preview-style
        verdicts instead of raising :class:`PolicyViolationError`.
        Block-severity violations render as
        ``"[!] Would be blocked by policy: <dep> -- <reason>"``
        and warn-severity as ``"[!] Policy warning: <dep> -- <reason>"``.
        The function always returns normally in dry-run mode.

    Returns
    -------
    (PolicyFetchResult | None, enforcement_active: bool)
        ``enforcement_active`` is ``True`` when a policy was found and
        its enforcement level is ``"warn"`` or ``"block"``.

    Raises
    ------
    PolicyViolationError
        When ``enforcement == "block"`` and at least one check fails
        **and** ``dry_run is False``.
        The caller should abort the install and exit non-zero.
        ``PolicyBlockError`` is a deprecated alias for the same class.
    """
    from apm_cli.policy.mcp_version_pinning import pin_roots

    root_mcp_deps = pin_roots(mcp_deps)  # refuses a plain list before any escape hatch
    # -- Escape hatches ------------------------------------------------
    from .discovery import policy_disabled_by_env

    if no_policy or policy_disabled_by_env():
        reason = "--no-policy" if no_policy else "APM_POLICY_DISABLE=1"
        logger.policy_disabled(reason)
        return None, False

    # -- Discovery (chain-aware: resolves extends: + merges) -----------
    if fetch_result is None:
        fetch_result = discover_policy_with_chain(project_root)

    # -- Route the outcome through the policy-outcome routing owner ---
    # Logging + fail-closed gating live in ``policy/outcome_routing.py``
    # so this preflight and the install-pipeline gate stay aligned.
    from .project_config import read_project_fetch_failure_default

    fetch_failure_default = read_project_fetch_failure_default(project_root)

    policy = route_discovery_outcome(
        fetch_result,
        logger=logger,
        fetch_failure_default=fetch_failure_default,
        raise_blocking_errors=not dry_run,
    )

    if policy is None:
        return fetch_result, False

    enforcement = policy.enforcement

    if enforcement == "off":
        return fetch_result, False

    # -- Enforcement (warn or block) -----------------------------------
    require_deps = None
    source_deps = getattr(apm_deps, "sources", None)
    if isinstance(apm_deps, (RequireOnlySubjects, RequiredGraphSubjects)):
        apm_deps_list = list(getattr(apm_deps, "deps", ()))
        if judges_require(policy):
            require_deps = list(apm_deps.graph())
    else:
        apm_deps_list = list(apm_deps)
    if registries is None and policy.registry_source.require:
        # A caller without a registry map (the MCP path) is judged against the
        # registries the package pipeline would resolve, never none (#5779).
        from ..core.scope import manifest_file
        from ..deps.registry.config_loader import manifest_effective_registries

        registries = manifest_effective_registries(manifest_file(project_root))
    if isinstance(bundled_deps, DenyOnlySubjects):
        audit_result = run_dependency_deny_check(apm_deps_list, policy, bundled_deps.deps)
    else:
        audit_result = _full_dependency_checks(
            apm_deps_list,
            policy,
            mcp_deps=mcp_deps,
            mcp_brought_in_by=mcp_brought_in_by,
            root_mcp_deps=root_mcp_deps,
            effective_target=effective_target,
            effective_target_source=effective_target_source,
            registries=registries,
            bundled_deps=bundled_deps,
            require_deps=require_deps,
            source_deps=source_deps,
        )

    attribution = fetch_attribution(fetch_result)
    if not dry_run:
        emit_passed_check_warnings(
            logger, audit_result.checks, source=fetch_result.source, attribution=attribution
        )
    if not audit_result.passed:
        if dry_run:
            render_dry_run_verdicts(logger, audit_result, enforcement, attribution)
        else:
            # -- Real install: push each violation to DiagnosticCollector
            for check in audit_result.failed_checks:
                emit_check_violations(
                    logger,
                    check,
                    severity="block" if enforcement == "block" else "warn",
                    source=fetch_result.source,
                    attribution=attribution,
                )

        if enforcement == "block" and not dry_run:
            raise PolicyViolationError(
                f"Install blocked by org policy: {len(audit_result.failed_checks)} check(s) failed",
                audit_result=audit_result,
                policy_source=fetch_result.source,
            )

    return fetch_result, True


def _full_dependency_checks(apm_deps_list, policy, *, bundled_deps, **checks):
    """Every dependency, MCP and target check an install preflight runs."""
    return run_dependency_policy_checks(
        apm_deps_list,
        lockfile=None,
        policy=policy,
        fail_fast=(policy.enforcement == "block"),
        # ``apm_deps`` is the caller's direct-deps list, so the
        # require_pinned_constraint check skips transitives (#1494).
        direct_dep_keys={d.get_unique_key() for d in apm_deps_list},
        bundled_deps=bundled_deps,
        **checks,
    )


def prefetch_identity_policy(policy_root: Path, *, no_policy: bool = False):
    """The blocking org policy that refuses a dependency before it is fetched.

    A deny or allow rule decides on the dependency identity alone, so a
    dependency the policy blocks is never contacted, cloned or cached.
    Returns ``None`` when policy is disabled, unusable or not blocking;
    the install gate then reports the outcome as before.
    """
    policy = enforced_entry_policy(policy_root, no_policy=no_policy)
    if policy is None or policy.enforcement != "block":
        return None
    return policy


def enforced_entry_policy(
    policy_root: Path, *, no_policy: bool = False, raise_blocking_errors: bool = False
):
    """The org policy an install entry reports on: ``block`` or ``warn``, else ``None`` (#4957).

    An entry outside the dependency pipeline (``--mcp``, a local bundle)
    reports the verdicts the pipeline reports with this policy. With
    *raise_blocking_errors*, a discovery outcome that blocks an install raises
    :class:`PolicyViolationError` instead of reading as no policy.
    """
    from .discovery import policy_disabled_by_env
    from .outcome_routing import resolve_trust_policy

    if no_policy or policy_disabled_by_env():
        return None
    policy = resolve_trust_policy(
        policy_root, announce=False, raise_blocking_errors=raise_blocking_errors
    )
    if policy is None or policy.enforcement not in ("block", "warn"):
        return None
    return policy


def identity_policy_denial(dependency, policy) -> str | None:
    """The reason *policy* refuses *dependency* by identity, else ``None``."""
    if policy is None:
        return None
    from .matcher import check_dependency_allowed

    allowed, reason = check_dependency_allowed(dependency, policy.dependencies)
    return None if allowed else reason


_IDENTITY_POLICY: ContextVar[object | None] = ContextVar("identity_policy", default=None)


@contextlib.contextmanager
def identity_policy_scope(policy_root: Path, *, no_policy: bool = False) -> Iterator[None]:
    """Make the blocking policy visible to package validation for one install."""
    policy = prefetch_identity_policy(Path(policy_root).resolve(), no_policy=no_policy)
    token = _IDENTITY_POLICY.set(policy)
    try:
        yield
    finally:
        _IDENTITY_POLICY.reset(token)


def active_identity_policy():
    """The blocking policy of the enclosing :func:`identity_policy_scope`, if any."""
    return _IDENTITY_POLICY.get()


def identity_policy_refuses(dependency) -> bool:
    """Whether the enclosing scope's policy refuses *dependency*, so it is never probed.

    The install's policy gate reports the refusal.
    """
    return identity_policy_denial(dependency, active_identity_policy()) is not None
