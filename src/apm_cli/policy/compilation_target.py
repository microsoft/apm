"""Check 11: the selected target profiles match ``compilation.target`` policy (#6968).

Split out of ``policy/policy_checks.py`` (file-length cap): ``enforce`` judges the
team's declared selection, ``allow`` the set the run deploys, both independently.
"""

from __future__ import annotations

import shlex
from dataclasses import replace
from typing import TYPE_CHECKING

from .attribution import allow_hit, value_hit
from .models import CheckResult

if TYPE_CHECKING:
    from .schema import CompilationPolicy


def _check_compilation_target(
    targets: tuple[str, ...] | None,
    policy: CompilationPolicy,
    *,
    source: str = "apm.yml",
    personal: tuple[str, ...] = (),
    deployed: tuple[str, ...] | None = None,
) -> CheckResult:
    """Check 11: the selected target profiles match compilation-target policy.

    *targets* must be an :attr:`EffectiveTargetDecision.canonical_targets`
    projection: aliases resolved, ``all`` expanded, MCP-only targets mapped to
    their primitive profile. ``None`` means nothing is selected; an empty tuple
    is a declared empty team (``targets: []``), which ``enforce`` judges (#6968).
    *personal* names this run's personal harnesses: ``allow`` judges them, never
    ``enforce``. *deployed*, when given, is the set this run deploys, which ``allow``
    judges instead of *targets* plus *personal* (a ``--target`` run deploys only its
    own set, while ``enforce`` still judges the team declaration).
    """
    from ..core.target_detection import (
        EffectiveTargetDecision,
        canonical_policy_target_name,
        canonical_policy_target_names,
    )

    enforce = canonical_policy_target_name(policy.target.enforce)
    allow = canonical_policy_target_names(policy.target.allow)

    if not enforce and allow is None:
        return CheckResult(
            name="compilation-target",
            passed=True,
            message="No compilation target restrictions configured",
        )

    if targets is None and not personal:
        return CheckResult(
            name="compilation-target",
            passed=True,
            message="No compilation target set in manifest",
        )

    target_list = list(targets or ())
    failures: list[CheckResult] = []
    if enforce and targets is not None:
        required = (
            EffectiveTargetDecision("all", "policy").canonical_targets or ()
            if enforce == "all"
            else (enforce,)
        )
        missing = [name for name in required if name not in target_list]
        if missing:
            failures.append(_enforce_failure(enforce, missing, target_list, source, policy))
    # allow is judged whether or not enforce is set (#6968): both can fail.
    if allow is not None:
        judged = (
            list(deployed)
            if deployed is not None
            else [*target_list, *(name for name in personal if name not in target_list)]
        )
        disallowed = [name for name in judged if name not in allow]
        if disallowed:
            failures.append(_allow_failure(disallowed, judged, allow, source, len(failures)))
    if failures:
        return _merged_failures(failures)

    return CheckResult(
        name="compilation-target",
        passed=True,
        message="Compilation target compliant",
    )


def _allow_failure(
    disallowed: list[str], judged: list[str], allow, source: str, index: int
) -> CheckResult:
    """The allow verdict for *disallowed*; *index* is its detail's position."""
    from ..core.target_detection import canonical_policy_target_names

    return CheckResult(
        name="compilation-target",
        passed=False,
        message=f"Target(s) {disallowed} not in allowed list {sorted(allow)}",
        details=[f"targets: {judged} (source: {source}), allowed: {sorted(allow)}"],
        rule_hits=(
            allow_hit(
                index,
                "compilation.target.allow",
                lambda listed: bool(
                    set(disallowed) - set(canonical_policy_target_names(listed) or ())
                ),
            ),
        ),
    )


def _merged_failures(failures: list[CheckResult]) -> CheckResult:
    """One compilation-target verdict naming every rule the selection fails."""
    if len(failures) == 1:
        return failures[0]
    first = failures[0]
    return CheckResult(
        name="compilation-target",
        passed=False,
        message="; ".join(failure.message for failure in failures),
        details=[detail for failure in failures for detail in failure.details],
        rule_hits=tuple(hit for failure in failures for hit in failure.rule_hits),
        remediations=first.remediations,
        next_step=first.next_step,
    )


def _enforce_failure(
    enforce: str, missing: list[str], target_list: list[str], source: str, policy
) -> CheckResult:
    """The enforce verdict, naming the add that declares the missing target (#6968)."""
    from ..core.remediation import TEAM_TARGETS_DECLARE

    names = " ".join(missing)  # every missing target, so running it clears enforce
    remedy = (TEAM_TARGETS_DECLARE.with_command(f"apm targets add {names}"),)
    return CheckResult(
        name="compilation-target",
        passed=False,
        message=f"Enforced target '{enforce}' not present in {target_list}",
        details=[f"targets: {target_list} (source: {source}), enforced: {enforce}"],
        rule_hits=(value_hit(0, "compilation.target.enforce", policy.target.enforce),),
        remediations=remedy,
        next_step=remedy[0].sentence(),
    )


def run_selection_enforce_failure(
    check: CheckResult, selected, *, user_scope, command: str = "install", allowed=()
) -> CheckResult:
    """*check* with a run-selection remedy where ``enforce`` names ``apm targets add``:
    at user scope, or outside a git checkout, ``enforce`` judges the run's own selection,
    so the remedy is that selection plus the missing targets, never a team edit the run
    would override (QL T2, T3). An auto-detected compile outside git that ``allow``
    refuses gets *allowed* (the allowed harnesses it detected) as its selection (#7520)."""
    from ..core.remediation import COMPILE_TARGETS_ALLOWED, USER_TARGETS_SELECT

    declare = [r for r in check.remediations if r.id == _DECLARE_ID]
    if check.passed or not (declare or (command == "compile" and allowed)):
        return check
    entry = USER_TARGETS_SELECT if declare else COMPILE_TARGETS_ALLOWED
    missing = shlex.split(declare[0].command)[3:] if declare else []
    selected = selected if declare else allowed
    names = ",".join([*selected, *(name for name in missing if name not in selected)])
    scope = " -g" if user_scope else ""
    # The command that was refused, so the remedy run verbatim is what converges (#7468).
    if command == "compile":
        remedy = entry.with_command(f"apm compile --target {names}")
    else:
        remedy = USER_TARGETS_SELECT.with_command(f"apm install{scope} --target {names}")
    kept = tuple(r for r in check.remediations if r.id != _DECLARE_ID)
    return replace(check, remediations=(remedy, *kept), next_step=remedy.sentence())


_DECLARE_ID = "team-targets-declare"  # the project add _enforce_failure names


def without_team_declare(check: CheckResult) -> CheckResult:
    """*check* without the ``apm targets add`` remedy, for a run where no selection can
    pass the policy, so that add would be refused again (#7520)."""
    kept = tuple(r for r in check.remediations if r.id != _DECLARE_ID)
    if len(kept) == len(check.remediations):
        return check
    return replace(check, remediations=kept, next_step=kept[0].sentence() if kept else "")
