"""Compile applies the org policy's ``compilation.target`` rules as install does (#7438).

The judgment is :func:`apm_cli.policy.compilation_target._check_compilation_target`,
the check ``apm install`` runs on the same target decision; this module only
gathers compile's inputs for it and reports its verdict before anything is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...core.command_logger import CommandLogger


def compile_policy(
    logger: CommandLogger, root: Path, *, user_scope: bool = False, strict: bool = True
) -> tuple[Any, str | None, bool] | None:
    """``(policy, source, unresolved)`` this compile applies, resolved once per command.

    Discovery is the trust readers' (:func:`discover_trust_policy`), whose cache
    serves a valid policy without a network request; a *strict* result is kept on
    *logger* so every compile check reads one resolution. ``None`` when the
    policy outcome refuses the command (already reported). ``strict=False``
    neither reports nor refuses an unusable policy and is not kept: the target
    check then applies only a policy that resolves, as compile did before it.
    """
    resolved = getattr(logger, "_apm_compile_policy", None)
    if isinstance(resolved, tuple):
        return resolved
    from ...core.scope import manifest_root
    from ...install.errors import PolicyViolationError
    from ...policy.outcome_routing import (
        classify_discovery_outcome,
        discover_trust_policy,
        resolve_trust_policy,
    )
    from ...policy.project_config import read_project_fetch_failure_default

    project = manifest_root(root, user_scope=user_scope)
    fetch = discover_trust_policy(project)
    try:
        policy = resolve_trust_policy(
            project,
            logger=logger if strict else None,
            announce=strict,
            raise_blocking_errors=strict,
            fetch_result=fetch,
        )
    except PolicyViolationError as exc:
        logger.error(str(exc))
        return None
    route = classify_discovery_outcome(
        fetch, fetch_failure_default=read_project_fetch_failure_default(project)
    )
    resolved = (policy, getattr(fetch, "source", None), route.unresolved)
    if strict:
        logger._apm_compile_policy = resolved
    return resolved


def compile_target_policy_allows(
    logger: CommandLogger, target: str | list[str] | None, root: Path
) -> bool:
    """Whether org policy lets this compile write for its targets.

    The team and the run's targets are the ones ``apm install`` judges for the
    same ``--target`` and apm.yml: ``enforce`` judges the team, ``allow`` what the
    run writes. ``enforcement: block`` reports the violation and refuses; ``warn``
    reports it once and allows.
    """
    reported = isinstance(getattr(logger, "_apm_compile_policy", None), tuple)
    resolved = compile_policy(logger, root, strict=False)
    if resolved is None:
        return False
    policy, source, unresolved = resolved
    if unresolved and not reported:
        # I7: an unusable policy is not refused here (as before #7438), never silently.
        logger.warning(
            "Org policy could not be resolved; its compilation.target rules were not "
            "enforced for this compile."
        )
    from ...install.overlay_withhold import policy_constrains_targets

    enforcement = getattr(policy, "enforcement", "block")
    if policy is None or enforcement == "off" or not policy_constrains_targets(policy):
        return True
    check = _target_check(policy, target, root)
    if check is None or check.passed:
        return True
    if enforcement == "warn":
        for subject in check.violation_subjects():
            logger.warning(f"Policy violation: {subject.ref} -- {subject.reason}")
        return True
    from ...core.command_logger import InstallLogger
    from ...policy.install_preflight import emit_check_violations

    # Install's violation renderer, so compile prints the line install prints.
    reporter = InstallLogger(logger.verbose, logger.dry_run, command="compile")
    emit_check_violations(reporter, check, severity="block", source=source)
    logger.refusal("Compile blocked by org policy (compilation target) -- nothing was written.")
    return False


def _target_check(policy: Any, target: str | list[str] | None, root: Path) -> Any:
    """The compilation-target verdict for this run, or ``None`` with no target to judge."""
    from ...core.errors import NoHarnessError
    from ...core.scope import manifest_file
    from ...core.target_detection import (
        EffectiveTargetDecision,
        resolve_manifest_target_decision,
    )
    from ...install.overlay_state import in_git_checkout
    from ...models.apm_package import APMPackage, package_target_selection
    from ...policy.compilation_target import (
        _check_compilation_target,
        run_selection_enforce_failure,
    )

    manifest = manifest_file(root)
    try:
        run = resolve_manifest_target_decision(
            root, manifest_path=manifest, explicit_target=target, create_config=False
        )
    except NoHarnessError:
        return None
    package = APMPackage.from_apm_yml(manifest) if manifest.is_file() else None
    declared = package_target_selection(package) if package is not None else None
    # Outside a git checkout no harness is personal: the run's own selection is the team.
    own_run = not in_git_checkout(root)
    if own_run or package is None:
        team = run
    elif declared is not None:
        team = EffectiveTargetDecision(declared, "apm.yml")
    else:
        run, team = _inferred_team(root, package, run)
    if run.canonical_targets is None:
        return None
    personal = tuple(n for n in run.canonical_targets if n not in (team.canonical_targets or ()))
    check = _check_compilation_target(
        team.canonical_targets,
        policy.compilation,
        source=team.source,
        personal=personal,
        deployed=run.canonical_targets,
    )
    if own_run and run.from_flag:
        check = run_selection_enforce_failure(check, run.canonical_targets, user_scope=False)
    return check


def _inferred_team(root: Path, package: Any, run: Any) -> tuple[Any, Any]:
    """``(run, team)`` for a project without ``targets:``, as install's targets phase and
    ``team_selection`` decide them: the team inferred from git through the team-split
    owner, which also replaces an unchosen run (a saved default, auto-detection)."""
    from ...core.target_detection import EffectiveTargetDecision
    from ...install.team_split import manifest_split, reteamed

    split = manifest_split(root, package, run.value if run.from_flag else None)
    if not (run.from_flag or run.from_manifest):
        run = reteamed(run, split)
    if split.mode == "inferred" and split.declared:
        return run, EffectiveTargetDecision(list(split.declared), run.source)
    return run, run
