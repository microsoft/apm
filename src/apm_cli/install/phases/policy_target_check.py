"""Post-targets target-aware policy check phase.

Runs AFTER ``targets.run(ctx)`` when the effective target is known.
Only checks target/compilation-related policy rules -- dependency
allow/deny/required and MCP checks already ran in the policy_gate
phase and must NOT be re-emitted here.

Design reference: plan.md section G, rubber-duck finding I6.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext

# Check IDs that are target/compilation-related in
# run_dependency_policy_checks.  Only these are processed; all other
# check IDs (dep allow/deny/required, MCP) already ran in the
# policy_gate phase and must not be double-emitted.
#
# Source: policy_checks.py _check_compilation_target -> name="compilation-target"
# This is the ONLY target-related check in the dep seam.  The other
# compilation checks (strategy, source-attribution) are disk-level
# concerns handled by the full run_policy_checks wrapper in audit.
TARGET_CHECK_IDS = frozenset({"compilation-target"})


def run(ctx: InstallContext) -> None:
    """Run target-aware policy checks after the targets phase.

    Skips entirely when:
    - ``policy_enforcement_active`` is ``False`` (gate phase already
      decided no enforcement -- no policy, fail-open, escape-hatched,
      enforcement=off, etc.)
    - no policy was fetched (``policy_fetch is None``)
    - the shared target decision is unrestricted (nothing selected)
    """
    # ------------------------------------------------------------------
    # 1. Skip if gate phase already determined no enforcement
    # ------------------------------------------------------------------
    if not ctx.policy_enforcement_active:
        return

    # ------------------------------------------------------------------
    # 2. Skip if no policy fetched or policy object is missing
    # ------------------------------------------------------------------
    if ctx.policy_fetch is None or ctx.policy_fetch.policy is None:
        return

    # ------------------------------------------------------------------
    # 3. Judge the shared EffectiveTargetDecision (--target, apm.yml,
    #    apm config target, or auto-detect) through its canonical projection.
    # ------------------------------------------------------------------
    from apm_cli.install.harness_overlay import policy_decision
    from apm_cli.install.overlay_policy import withhold_refused_personal

    # A detected personal harness a blocking rule refuses is withheld before any write
    # (#5955 clause 8); a stated one is judged exactly like a team one (S4).
    withhold_refused_personal(ctx, ctx.policy_fetch.policy)
    target_decision = policy_decision(ctx, ctx.target_decision)
    if target_decision is None or target_decision.canonical_targets is None:
        return  # no target to check -- trivially passes
    # enforce judges the team's selection (targets: [] included); this run's personal
    # harnesses are judged by allow only (#6968).
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.overlay_policy import judges_run_decision, team_selection
    from apm_cli.models.apm_package import package_target_selection

    own_run = judges_run_decision(ctx)
    declared = (
        not own_run
        and ctx.apm_package is not None
        and package_target_selection(ctx.apm_package) is not None
    )
    team = EffectiveTargetDecision(
        team_selection(ctx), "apm.yml" if declared else target_decision.source
    )
    personal = tuple(
        n for n in target_decision.canonical_targets if n not in (team.canonical_targets or ())
    )

    from apm_cli.install.overlay_services import note_judged_targets

    note_judged_targets(target_decision.canonical_targets)  # the service stage reads it

    # ------------------------------------------------------------------
    # 4. Run policy checks with effective_target populated
    # ------------------------------------------------------------------
    from apm_cli.policy.policy_checks import run_dependency_policy_checks

    policy = ctx.policy_fetch.policy

    registries_map = getattr(ctx.apm_package, "registries", None) if ctx.apm_package else None

    audit_result = run_dependency_policy_checks(
        ctx.deps_to_install,
        lockfile=ctx.existing_lockfile,
        policy=policy,
        effective_target=team.canonical_targets,
        effective_target_source=team.source,
        effective_personal_targets=personal,
        effective_deployed_targets=target_decision.canonical_targets,
        fetch_outcome=ctx.policy_fetch.outcome,
        fail_fast=False,  # ensure target check runs even if dep checks re-pass
        registries=registries_map,
        direct_dep_keys={d.get_unique_key() for d in getattr(ctx, "all_apm_deps", []) or []},
        declared_refs=getattr(ctx, "declared_direct_refs", None) or None,
    )

    # ------------------------------------------------------------------
    # 5. Filter to target-related checks only -- do NOT double-emit
    #    dep-policy violations that already surfaced in the gate phase.
    # ------------------------------------------------------------------
    from apm_cli.install.phases.policy_gate import PolicyViolationError
    from apm_cli.policy.install_preflight import emit_check_violations, fetch_attribution

    enforcement = policy.enforcement
    has_blocking = False

    for check in audit_result.checks:
        if check.name not in TARGET_CHECK_IDS:
            continue  # already handled by policy_gate
        if check.passed:
            continue
        user_scope = getattr(ctx, "scope", None) is InstallScope.USER
        if own_run and (user_scope or target_decision.from_flag):
            # The run's own selection is judged and no team edit changes it (T2, T3).
            from apm_cli.policy.compilation_target import run_selection_enforce_failure

            check = run_selection_enforce_failure(
                check, target_decision.canonical_targets, user_scope=user_scope
            )

        severity = "block" if enforcement == "block" else "warn"

        if ctx.logger:
            emit_check_violations(
                ctx.logger,
                check,
                severity=severity,
                source=getattr(getattr(ctx, "policy_fetch", None), "source", None),
                attribution=fetch_attribution(getattr(ctx, "policy_fetch", None)),
            )

        if severity == "block":
            has_blocking = True

    if has_blocking:
        raise PolicyViolationError(
            "Install blocked by org policy (compilation target) -- see violations above"
        )
    from apm_cli.install.overlay_withhold import policy_constrains_targets

    if enforcement != "block" or not policy_constrains_targets(policy):
        return  # a warn-only or target-free policy refuses no server landing
    from apm_cli.install.overlay_services import publish_judged_services

    # The service stage writes only the (server, target) pairs judged here (#6608 FPpH4).
    publish_judged_services(ctx, target_decision.canonical_targets)
