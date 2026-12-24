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


# The command's ``--target`` (kept for the rechecks before each render, #7468) and
# the personal harnesses policy withholds from the personal-instruction writer.
_TARGET_ARGS = "_apm_compile_target_args"
_WITHHELD = "_apm_compile_withheld"


def carry_policy_warnings(source: CommandLogger, target: CommandLogger) -> None:
    """Let *target* know the policy warnings *source* already printed, so a later check
    in the same command (watch startup) does not print them again (#7520)."""
    warned = getattr(source, "_apm_policy_warned", None)
    if isinstance(warned, set):
        target._apm_policy_warned = warned


def _warn_once(logger: CommandLogger, message: str) -> None:
    """One ``[!]`` per message per compile: the entry check and each recheck before a
    render judge the same targets (``_forget_compile_policy`` starts a watch rebuild)."""
    warned = getattr(logger, "_apm_policy_warned", None)
    warned = warned if isinstance(warned, set) else set()
    if message not in warned:
        logger.warning(message)
        warned.add(message)
    logger._apm_policy_warned = warned


def compile_target_policy_allows(
    logger: CommandLogger,
    target: str | list[str] | None,
    root: Path,
    *,
    rebuild: bool = False,
    single_agents: bool = False,
) -> bool:
    """Whether org policy lets this compile write for its targets.

    The team and the run's targets are the ones ``apm install`` judges for the
    same ``--target`` and apm.yml: ``enforce`` judges the team, ``allow`` what the
    run writes. ``enforcement: block`` reports the violation and refuses; ``warn``
    reports it once and allows. A personal harness the rule refuses is withheld
    from its personal instruction file with one ``[!]`` (:func:`withheld_personal`),
    as install withholds it. *rebuild* (a ``--watch`` rebuild) refuses with the
    violation line alone, and the watcher keeps running.
    """
    if _TARGET_ARGS not in vars(logger):
        setattr(logger, _TARGET_ARGS, (target, single_agents))
    setattr(logger, _WITHHELD, ())
    reported = isinstance(getattr(logger, "_apm_compile_policy", None), tuple)
    resolved = compile_policy(logger, root, strict=False)
    if resolved is None:
        return False
    policy, source, unresolved = resolved
    if unresolved and not reported:
        # I7: an unusable policy is not refused here (as before #7438), never silently.
        _warn_once(
            logger,
            "Org policy could not be resolved; its compilation.target rules were not "
            "enforced for this compile.",
        )
    from ...install.overlay_withhold import policy_constrains_targets

    enforcement = getattr(policy, "enforcement", "block")
    if policy is None or enforcement == "off" or not policy_constrains_targets(policy):
        return True
    selection = compile_selection(root, target)
    check = _target_check(policy, selection, root)
    if check is not None and not check.passed:
        if enforcement == "warn":
            for subject in check.violation_subjects():
                _warn_once(logger, f"Policy violation: {subject.ref} -- {subject.reason}")
            return True
        from ...core.command_logger import InstallLogger
        from ...policy.install_preflight import emit_check_violations

        # Install's violation renderer, so compile prints the line install prints.
        reporter = InstallLogger(logger.verbose, logger.dry_run, command="compile")
        emit_check_violations(reporter, check, severity="block", source=source)
        if not rebuild:
            logger.refusal(
                "Compile blocked by org policy (compilation target) -- nothing was written."
            )
        return False
    setattr(
        logger,
        _WITHHELD,
        _withhold_personal(logger, policy, source, selection, root, target, single_agents),
    )
    return True


def recheck_target_policy(logger: CommandLogger, root: Path) -> bool:
    """:func:`compile_target_policy_allows` again, under the lifecycle lock right before a
    render (#7468): pre-compile scripts or a concurrent command may have changed the
    targets since the check at command entry. Prints nothing it already printed."""
    args = getattr(logger, _TARGET_ARGS, None)
    target, single_agents = args if isinstance(args, tuple) else (None, False)
    return compile_target_policy_allows(logger, target, root, single_agents=single_agents)


def withheld_personal(logger: CommandLogger | None) -> tuple[str, ...]:
    """The personal harnesses the last check withheld from their instruction files."""
    withheld = getattr(logger, _WITHHELD, ()) if logger is not None else ()
    return withheld if isinstance(withheld, tuple) else ()


def _withhold_personal(
    logger: CommandLogger,
    policy: Any,
    source: str | None,
    selection: Any,
    root: Path,
    target: Any,
    single_agents: bool,
) -> tuple[str, ...]:
    """The personal harnesses whose personal instruction file the target rule refuses
    beside what this compile renders: ``enforce`` reads the team, ``allow`` the rendered
    targets plus the harness (``refused_personal``)."""
    from ...compilation.personal_instructions import (
        personal_compile_applies,
        personal_harnesses,
        policy_withheld_note,
    )

    if selection is None or not personal_compile_applies(root):
        return ()
    names = personal_harnesses(root, target, single_agents)
    if not names:
        return ()
    from ...install.overlay_policy import refused_personal, target_rule

    run, team = selection
    refused = refused_personal(team.canonical_targets, run.canonical_targets, names, policy)
    if policy.enforcement != "block":
        for name in refused:
            _warn_once(
                logger,
                f"Policy violation: {name} -- org policy compilation.target "
                f"{target_rule(policy)} (source: {source or 'org policy'})",
            )
        return ()
    for name in refused:
        why = f"org policy compilation.target {target_rule(policy)}"
        _warn_once(logger, policy_withheld_note(name, f"{why} (source: {source or 'org policy'})"))
    return refused


def compile_selection(root: Path, target: str | list[str] | None) -> tuple[Any, Any] | None:
    """``(run, team)``: the targets this compile writes and the team it judges, from
    install's one decision owner (``resolve_manifest_target_decision``); ``None`` with
    no harness to judge."""
    from ...core.errors import NoHarnessError
    from ...core.scope import manifest_file
    from ...core.target_detection import (
        EffectiveTargetDecision,
        resolve_manifest_target_decision,
    )
    from ...install.overlay_state import in_git_checkout
    from ...models.apm_package import APMPackage, package_target_selection

    manifest = manifest_file(root)
    outside_git = not in_git_checkout(root)
    try:
        run = resolve_manifest_target_decision(
            root, manifest_path=manifest, explicit_target=target, create_config=False
        )
    except NoHarnessError:
        run = None
    if outside_git and (run is None or not (run.from_flag or run.from_manifest or _saved(run))):
        run = _rendered_auto_detect(root)  # what compile's own auto-detection writes
    if run is None:
        return None
    package = APMPackage.from_apm_yml(manifest) if manifest.is_file() else None
    declared = package_target_selection(package) if package is not None else None
    # Outside a git checkout no harness is personal: the run's own selection is the team.
    if outside_git or package is None:
        return run, run
    if declared is not None:
        return run, EffectiveTargetDecision(declared, "apm.yml")
    return _inferred_team(root, package, run)


def _saved(decision: Any) -> bool:
    from ...core.target_detection import CONFIG_TARGET_SOURCE

    return decision.source == CONFIG_TARGET_SOURCE


def _rendered_auto_detect(root: Path) -> Any:
    """Outside git with nothing chosen, the targets compile's auto-detection renders
    (``detect_target``, as ``_resolve_effective_target`` falls back to), so the check
    judges every root file the compile then writes (#7468); ``None`` for AGENTS.md only."""
    from ...core.target_detection import EffectiveTargetDecision, detect_target

    value, reason = detect_target(project_root=root, explicit_target=None)
    if value == "minimal":
        return None
    return EffectiveTargetDecision(value, f"auto-detect ({reason})")


def saved_target_selection(root: Path) -> str | list[str] | None:
    """The saved ``apm config target`` this compile writes for, outside a git checkout
    and when neither ``--target`` nor apm.yml ``targets:`` chooses (#7468): install's
    decision owner picks it there, so compile renders what the policy judges."""
    from ...core.scope import manifest_file
    from ...core.target_detection import CONFIG_TARGET_SOURCE, resolve_manifest_target_decision
    from ...install.overlay_state import in_git_checkout

    if in_git_checkout(root):
        return None
    decision = resolve_manifest_target_decision(
        root,
        manifest_path=manifest_file(root),
        explicit_target=None,
        auto_detect=False,
        create_config=False,
    )
    return decision.value if decision.source == CONFIG_TARGET_SOURCE else None


def _target_check(policy: Any, selection: tuple[Any, Any] | None, root: Path) -> Any:
    """The compilation-target verdict for this run, or ``None`` with no target to judge."""
    from ...install.overlay_state import in_git_checkout
    from ...policy.compilation_target import (
        _check_compilation_target,
        run_selection_enforce_failure,
        without_team_declare,
    )

    if selection is None:
        return None
    run, team = selection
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
    if run.from_flag and not in_git_checkout(root):
        check = run_selection_enforce_failure(
            check, run.canonical_targets, user_scope=False, command="compile"
        )
    elif str(run.source).startswith("auto-detect") and not in_git_checkout(root):
        converging = _converging_selection(root, policy)
        if converging:
            check = run_selection_enforce_failure(
                check, converging, user_scope=False, command="compile", allowed=converging
            )
        else:
            check = without_team_declare(check)  # its add would fail again: no step prints
    return check


def _converging_selection(root: Path, policy: Any) -> tuple[str, ...]:
    """The ``--target`` an auto-detected compile outside git converges with (#7520): the
    harnesses install's auto-detection picks here that ``allow`` permits, plus any target
    ``enforce`` requires that ``allow`` permits, judged by the same check; ``()`` when
    no such selection passes, so no remedy is printed."""
    from ...core.errors import NoHarnessError
    from ...core.scope import manifest_file
    from ...core.target_detection import (
        EffectiveTargetDecision,
        canonical_policy_target_name,
        canonical_policy_target_names,
        resolve_manifest_target_decision,
    )
    from ...policy.compilation_target import _check_compilation_target

    rules = policy.compilation.target
    allow = canonical_policy_target_names(rules.allow)
    enforce = canonical_policy_target_name(rules.enforce)
    try:
        detected = resolve_manifest_target_decision(
            root, manifest_path=manifest_file(root), explicit_target=None, create_config=False
        ).canonical_targets
    except NoHarnessError:
        detected = ()
    required = ()
    if enforce:
        everything = EffectiveTargetDecision("all", "policy").canonical_targets or ()
        required = everything if enforce == "all" else (enforce,)
    chosen = [n for n in sorted(detected or ()) if allow is None or n in allow]
    chosen += [n for n in required if n not in chosen and (allow is None or n in allow)]
    if not chosen:
        return ()
    decision = EffectiveTargetDecision(chosen, "--target flag")
    verdict = _check_compilation_target(
        decision.canonical_targets, policy.compilation, deployed=decision.canonical_targets
    )
    return tuple(chosen) if verdict.passed else ()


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
