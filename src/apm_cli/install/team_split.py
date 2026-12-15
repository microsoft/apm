"""The run's one team split: the single ``split_declared_targets`` call (#5955).

Personal routing (``install/harness_overlay.py``) and the team lockfile seam
both read this split, so a run splits once and both sides agree. Without
apm.yml ``targets:`` the team is inferred from git (``core/team_inputs``);
with ``targets:`` declared nothing is read from git.
"""

from __future__ import annotations

from apm_cli.core.target_detection import EffectiveTargetDecision, TargetSplit


def team_split(ctx) -> TargetSplit | None:
    """Split this run's ``--target`` against the team set, once per run.

    Only a real ``--target`` flag is split. A saved ``apm config target`` is
    this developer's personal default, never a team selection (#6612).
    """
    if ctx.target_split is not None:
        return ctx.target_split
    package = getattr(ctx, "apm_package", None)
    if package is None:
        return None
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    manifest_target = package_target_selection(package)
    decision = getattr(ctx, "target_decision", None)
    explicit = ctx.target_override if decision is None or decision.from_flag else None
    inferred = None
    if manifest_target is None and not _user_scope(ctx):
        from apm_cli.core.team_inference import infer_team_set
        from apm_cli.core.team_inputs import gather_team_inputs

        inferred = infer_team_set(*gather_team_inputs(ctx.project_root))
    ctx.inferred_team = inferred
    ctx.target_split = split_declared_targets(
        manifest_target, explicit, inferred=inferred, user_scope=_user_scope(ctx)
    )
    return ctx.target_split


def team_decision(ctx, decision: EffectiveTargetDecision) -> EffectiveTargetDecision:
    """Deploy the inferred team when only a saved default chose the targets (#6612).

    ``--target`` and apm.yml ``targets:`` keep their decision; so does a run
    with no inferred team, or an empty one (today's selection).
    """
    if decision.value is None or decision.from_flag or decision.from_manifest:
        return decision
    split = team_split(ctx)
    if split is None or split.mode != "inferred" or not split.team:
        return decision
    return EffectiveTargetDecision(list(split.team), split.source)


def announce_inferred_team(ctx) -> None:
    """Print the one ``[i]`` line about the inferred team, once per clone.

    Silent under ``--dry-run`` and ``apm lock``: neither claims the clone's line.
    """
    if ctx.inferred_team is None or ctx.dry_run or ctx.lockfile_only or ctx.logger is None:
        return
    from apm_cli.core.team_inputs import inferred_team_notice

    line = inferred_team_notice(ctx.project_root, ctx.inferred_team)
    if line:
        ctx.logger.info(line)


def _user_scope(ctx) -> bool:
    from apm_cli.core.scope import InstallScope

    return ctx.scope is InstallScope.USER
