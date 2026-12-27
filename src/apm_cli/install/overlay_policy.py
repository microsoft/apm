"""Org target policy over this run's detected personal harnesses (#5955 SAFETY clause 8).

A detected or saved personal harness that a blocking ``compilation.target`` rule
refuses is withheld before any write: one [!] names it and the rule, and the
team install proceeds. A harness the command states (``--target``/``--runtime``)
is judged with the team decision and refuses the run as before (QL). Judged by
the compilation-target check itself (policy/policy_checks.py), never a copy.
"""

from __future__ import annotations

from collections.abc import Iterable


def withhold_refused_personal(ctx, policy) -> tuple[str, ...]:
    """Drop from ``ctx`` each detected personal harness a blocking target rule refuses.

    Each is judged next to the team's targets, so ``enforce`` still reads the
    whole selection; a refused team set is left to the team check, which blocks.
    Returns the harnesses withheld (also kept on ``ctx.policy_withheld``).
    """
    from apm_cli.install.harness_overlay import SOURCE_FLAG

    if getattr(ctx, "policy_withheld", ()):  # judged once, before any root (targets phase)
        return ctx.policy_withheld
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    if not personal or policy.enforcement != "block" or ctx.personal_source == SOURCE_FLAG:
        return ()
    withheld = _refused_beside_team(ctx, personal, policy)
    if not withheld or (set(withheld) == set(personal) and not _team_names(ctx)):
        # No team and every candidate refused: nothing would deploy, so the run's one
        # policy check judges them and refuses before any write (v0.42.0, QL 04:11).
        return ()
    ctx.personal_targets = tuple(name for name in personal if name not in withheld)
    ctx.personal_source = ctx.personal_source if ctx.personal_targets else ""
    _drop_created_roots(ctx, [t for t in ctx.targets if t.name in withheld])
    ctx.targets = [t for t in ctx.targets if t.name not in withheld]
    ctx.policy_withheld = withheld
    if ctx.logger:
        source = getattr(ctx.policy_fetch, "source", None) or "org policy"
        for name in withheld:
            ctx.logger.warning(
                f"Not deploying personal harness {name}: org policy compilation.target "
                f"{_rule(policy)} (source: {source})"
            )
    return withheld


def withhold_before_roots(ctx) -> tuple[str, ...]:
    """Withhold refused detected personal harnesses as soon as targets are chosen, so a
    project path colliding with a withheld harness's root never fails the team run."""
    fetch = getattr(ctx, "policy_fetch", None)
    if not getattr(ctx, "policy_enforcement_active", False) or fetch is None:
        return ()
    return withhold_refused_personal(ctx, fetch.policy) if fetch.policy is not None else ()


def policy_admitted(ctx, choice) -> tuple[str, ...]:
    """*choice*'s harnesses once policy withholds the refused ones: judged before any
    tracked-output check or advice, so a refused harness is named once, never recommended."""
    ctx.personal_targets, ctx.personal_source = choice.harnesses, choice.source
    withhold_before_roots(ctx)
    return ctx.personal_targets


def policy_withheld(ctx) -> tuple[str, ...]:
    """The personal harnesses policy withheld in this command (none on a bare context),
    plus each harness this clone's receipt holds that a blocking target rule refuses: a
    saved choice that no longer names it never retires its files while the rule stands
    (#6915 review)."""
    withheld = tuple(getattr(ctx, "policy_withheld", ()))
    policy, root = _blocking_policy(ctx), getattr(ctx, "project_root", None)
    if policy is None or root is None:
        return withheld
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        held = {name for entry in load_receipt(root).values() for name in entry.consumers}
    except OverlayStateUnreadable:  # named elsewhere; an unreadable record retires nothing
        return withheld
    return withheld + _refused_beside_team(ctx, sorted(held - set(withheld)), policy)


def unrefused(ctx, choice):
    """*choice* without the harnesses a blocking target rule refuses: a harness the org
    policy refuses is never recommended or recorded as hinted (#6915 review)."""
    from dataclasses import replace

    policy = _blocking_policy(ctx)
    refused = _refused_beside_team(ctx, choice.harnesses, policy) if policy else ()
    kept = tuple(name for name in choice.harnesses if name not in refused)
    return replace(choice, harnesses=kept) if refused else choice


def _blocking_policy(ctx):
    """This command's org policy when its target rule blocks, else ``None``."""
    fetch = getattr(ctx, "policy_fetch", None)
    policy = getattr(fetch, "policy", None)
    if not getattr(ctx, "policy_enforcement_active", False) or policy is None:
        return None
    return policy if policy.enforcement == "block" else None


def team_selection(ctx) -> list[str] | None:
    """The team selection ``enforce`` judges (#6968), through the canonical team split.

    Team mode judges the whole team: the manifest's declared ``targets:`` (``[]``
    included), else the team inferred for this run, so a ``--target`` outside the team
    names a personal harness, which ``allow`` alone judges. User scope and a project
    outside a git checkout have no personal harness: the effective run decision is
    judged, never an unused manifest selection (v0.42.0 outside git). An undeclared
    project with an empty inferred team keeps the run decision.
    """
    from apm_cli.models.apm_package import package_target_selection

    decision = getattr(ctx, "target_decision", None)
    run = decision.value if decision is not None else None
    package = getattr(ctx, "apm_package", None)
    if judges_run_decision(ctx):
        selected = run
    else:
        selected = package_target_selection(package) if package is not None else None
        if selected is None:
            team = _inferred_team(ctx)
            selected = run if team is None else team
    if selected is None:
        return None
    return [selected] if isinstance(selected, str) else list(selected)


def judges_run_decision(ctx) -> bool:
    """Whether ``enforce`` judges this run's own selection: user scope, or a project
    outside a git checkout, where no harness is personal (v0.42.0 outside git)."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.overlay_state import in_git_checkout

    if getattr(ctx, "scope", None) is InstallScope.USER:
        return True
    root = getattr(ctx, "project_root", None)
    return root is not None and not in_git_checkout(root)


def _inferred_team(ctx) -> list[str] | None:
    """This run's inferred team (team mode, undeclared), else ``None``. An empty inferred
    team with a personal harness deploying is judged as the one set that deploys, empty
    plus personal (QL): ``enforce`` by inclusion, never skipped for what deploys."""
    if _empty_inferred(ctx):
        return list(ctx.personal_targets)
    from apm_cli.install.team_split import team_split

    split = team_split(ctx)
    if split is None or split.mode != "inferred" or not split.declared:
        return None
    return list(split.declared)


def _empty_inferred(ctx) -> bool:
    """Whether this run's team is an empty inferred one beside a deploying personal
    harness (a declared ``targets: []`` is the team's own selection, never this)."""
    if not getattr(ctx, "personal_targets", ()):
        return False
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.team_split import team_split
    from apm_cli.models.apm_package import package_target_selection

    package = getattr(ctx, "apm_package", None)
    if getattr(ctx, "scope", None) is InstallScope.USER or (
        package is not None and package_target_selection(package) is not None
    ):
        return False
    split = team_split(ctx)
    return split is not None and split.mode == "inferred" and not split.declared


def _team_names(ctx) -> list[str]:
    """The team's targets this run judges (none for an empty or absent team)."""
    return [] if _empty_inferred(ctx) else team_selection(ctx) or []


def _refused_beside_team(ctx, names, policy) -> tuple[str, ...]:
    """Of *names*, those *policy* refuses next to the team's targets; none when the team
    set itself is refused (the team check blocks that run). Beside an empty inferred
    team, ``allow`` judges each member and the run's check judges ``enforce`` on the
    one set that deploys."""
    if _empty_inferred(ctx):
        return tuple(name for name in names if _refused(None, [name], policy))
    named = team_selection(ctx)
    return refused_beside(None if named is None else list(named), names, policy)


def refused_beside(team: list[str] | None, names, policy) -> tuple[str, ...]:
    """Of the personal harnesses *names*, those *policy* refuses beside *team*; none when
    the team set itself is refused (the team check blocks that run). Install's verdict,
    also read by ``apm compile`` for its personal instruction files (#7468)."""
    team = None if team is None else [name for name in team if name not in names]
    if not names or _refused(team, (), policy) or not _refused(team, names, policy):
        return ()  # a selection that passes as a whole refuses no member alone (#6915)
    return tuple(name for name in names if _refused(team, [name], policy))


def cleanup_withheld(ctx) -> tuple[str, ...]:
    """The personal harnesses whose receipted files team orphan cleanup leaves to the
    overlay: those policy withheld, or every harness when this command withheld all
    personal writes (an unreadable record or exclude block: the overlay retires nothing)."""
    from apm_cli.install.overlay_withhold import personal_writes_withheld

    if personal_writes_withheld(ctx):
        from apm_cli.integration.targets import KNOWN_TARGETS

        return tuple(KNOWN_TARGETS)
    return policy_withheld(ctx)


def save_unwithheld(ctx, harnesses: Iterable[str]) -> None:
    """Save the detected choice once the install commits, less what policy withheld: a
    refused harness leaves no personal state behind (#6608 FDbGS), and an allowed one
    detected beside it is saved, so a later install keeps deploying it (#6880)."""
    withheld = set(getattr(ctx, "policy_withheld", ()))
    admitted = [name for name in harnesses if name not in withheld]
    if withheld and not admitted:
        return
    from apm_cli.install.harness_overlay import save_choice

    save_choice(ctx.project_root, admitted)


def _drop_created_roots(ctx, profiles) -> None:
    """Remove the empty target roots the targets phase created for withheld *profiles*,
    so a withheld harness leaves no folder behind."""
    created = list(getattr(ctx, "created_target_roots", None) or ())
    if not created or not profiles:
        return
    roots = {profile.deploy_path(ctx.project_root) for profile in profiles}
    mine = [root for root in created if root in roots]
    if not mine:
        return
    from apm_cli.install.deploy_snapshot import remove_empty_directories

    remove_empty_directories(mine)
    ctx.created_target_roots[:] = [root for root in created if root not in mine]


def _refused(team: list[str] | None, personal, policy) -> bool:
    """Whether *policy* refuses *personal* beside *team*: ``enforce`` judges the team
    selection (``None`` when undeclared), ``allow`` the personal harnesses too (#6968)."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.policy.compilation_target import _check_compilation_target

    judged = EffectiveTargetDecision(team, "apm.yml")  # None stays undeclared
    mine = EffectiveTargetDecision(list(personal), "personal").canonical_targets or ()
    check = _check_compilation_target(judged.canonical_targets, policy.compilation, personal=mine)
    return not check.passed


def refused_personal(team, rendered, names, policy) -> tuple[str, ...]:
    """Of the personal harnesses *names*, those *policy* refuses beside a run that renders
    *rendered* for *team* (compile, #7468): ``enforce`` reads the team declaration,
    ``allow`` what renders plus each harness."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.policy.compilation_target import _check_compilation_target

    judged = EffectiveTargetDecision(None if team is None else list(team), "apm.yml")
    rendered = tuple(rendered or ())
    return tuple(
        name
        for name in names
        if not _check_compilation_target(
            judged.canonical_targets,
            policy.compilation,
            personal=(name,),
            deployed=(*rendered, name),
        ).passed
    )


def target_rule(policy) -> str:
    """The target rule a refused personal harness is named with (allow, else enforce)."""
    return _rule(policy)


def _rule(policy) -> str:
    from apm_cli.core.target_detection import (
        canonical_policy_target_name,
        canonical_policy_target_names,
    )

    target = policy.compilation.target
    allow = canonical_policy_target_names(target.allow)
    if allow is not None:  # a personal harness is refused by allow only (#6968)
        return f"allows only {', '.join(allow)}"
    return f"enforces {canonical_policy_target_name(target.enforce)}"
