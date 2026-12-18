"""The run's one team split: the single ``split_declared_targets`` call (#5955).

Personal routing (``install/harness_overlay.py``) and the team lockfile seam
both read this split, so a run splits once and both sides agree. Without
apm.yml ``targets:`` the team is inferred from git (``core/team_inputs``);
with ``targets:`` declared nothing is read from git.
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.core.target_detection import (
    FLAG_TARGET_SOURCE,
    MANIFEST_TARGET_SOURCE,
    EffectiveTargetDecision,
    TargetSplit,
)

# Sources the user chose: the inferred team never replaces them.
_CHOSEN = frozenset({FLAG_TARGET_SOURCE, MANIFEST_TARGET_SOURCE})


def team_split(ctx) -> TargetSplit | None:
    """Split this run's ``--target`` against the team set, once per run.

    Only a real ``--target`` flag is split. A saved ``apm config target`` is
    this developer's personal default, never a team selection (#6612).
    """
    cached = getattr(ctx, "target_split", None)
    if isinstance(cached, TargetSplit):
        return cached
    package = getattr(ctx, "apm_package", None)
    if package is None:
        return None
    decision = getattr(ctx, "target_decision", None)
    # Before the targets phase resolves a decision, target_override holds only the
    # CLI --target value, so a missing decision means the override is the flag.
    from_flag = not isinstance(decision, EffectiveTargetDecision) or decision.from_flag
    explicit = getattr(ctx, "target_override", None) if from_flag else None
    ctx.inferred_team, ctx.target_split = _split(
        getattr(ctx, "project_root", None), package, explicit, user_scope=_user_scope(ctx)
    )
    return ctx.target_split


def _split(project_root, package, explicit, *, user_scope: bool):
    """``(inferred team, split)``: the one core of :func:`team_split` and
    :func:`manifest_split`. Without apm.yml ``targets:`` (project scope) the team is
    inferred from the committed lock and git-tracked root markers."""
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    manifest_target = package_target_selection(package)
    inferred = None
    if manifest_target is None and project_root is not None and not user_scope:
        inferred = _team_for(Path(project_root), explicit)
    split = split_declared_targets(
        manifest_target, explicit, inferred=inferred, user_scope=user_scope
    )
    return inferred, split


def _team_for(project_root: Path, explicit):
    """The inferred team a ``--target`` of *explicit* splits against, ``None`` for none.

    A new project's explicit ``--target`` selects its team, as before team inference:
    the user chose it on purpose (INT on #6616, P01). The one rule the package split
    and the service split share, so MCP/LSP land where the package files do.
    """
    inferred = _inferred_team(project_root)
    if inferred is not None and explicit and _new_project(project_root):
        return None
    return inferred


def _new_project(project_root) -> bool:
    from apm_cli.core.team_inputs import no_lock_anywhere

    return no_lock_anywhere(Path(project_root))


def _inferred_team(project_root: Path):
    """The inferred team of a project without ``targets:``; ``None`` outside git or unknown.

    Inferred once per command (an invocation memo by project): every stage of one run,
    the service stage included, splits against the same team.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.write_seam import is_previewing

    memo = invocation_memo(_TEAM_MEMO)
    key = Path(project_root).resolve().as_posix()
    if memo is not None and key in memo:
        return memo[key]
    if is_previewing():
        return None  # a preview spawns no git: it previews today's (legacy) selection
    team = _infer(Path(project_root))
    if memo is not None:
        memo[key] = team
    return team


_TEAM_MEMO = "inferred-team"


def _infer(project_root: Path):
    from apm_cli.core.team_inference import infer_team_set
    from apm_cli.core.team_inputs import TeamInputsUnknown, gather_team_inputs

    try:
        return infer_team_set(*gather_team_inputs(project_root))
    except TeamInputsUnknown as unknown:
        # Never a guessed team: legacy mode has no personal harness, so no
        # personal file is written this run (QL condition 2 on #6616).
        _name_unknown_team(project_root, str(unknown))
        return None


def defers_markerless(project_root) -> bool:
    """Whether a checkout without ``targets:`` and with no harness marker defers its
    target decision to the targets phase: it has an inferred team (#6616), which
    deploys with this developer's harnesses (:func:`inferred_resolution`)."""
    return _inferred_team(Path(project_root)) is not None


_NAMED_UNKNOWN: set[str] = set()


def _name_unknown_team(project_root: Path, reason: str) -> None:
    """Say once per project and process that the team could not be inferred."""
    key = project_root.resolve().as_posix()
    if key in _NAMED_UNKNOWN:
        return
    _NAMED_UNKNOWN.add(key)
    from apm_cli.utils.console import _rich_warning

    _rich_warning(
        f"The team's harnesses could not be inferred ({reason}), so no personal "
        "harness files are written this run. Declare the team in apm.yml targets:, "
        "or let git read the checkout, then install again.",
        symbol="warning",
    )


def manifest_split(
    project_root, manifest, explicit=None, *, user_scope: bool = False
) -> TargetSplit:
    """The team split for a caller holding only the project and its manifest (no run).

    The same core as :func:`team_split` (:func:`_split`): without apm.yml ``targets:`` the team is
    inferred from git, so a replay check, the MCP refusal and a promotion see the
    team a full run would (#5955).
    """
    return _split(project_root, manifest, explicit, user_scope=user_scope)[1]


def split_against_team(
    ctx, package, names: list[str] | None, *, from_flag: bool = False
) -> TargetSplit:
    """Split a service decision's *names* against the run's team set.

    MCP and LSP decide their runtimes apart from the targets phase; this keeps
    that split in the one owner, against the same team (declared, or inferred
    for this run) the package targets use. *from_flag*: *names* are a real
    ``--target``, which in a new project selects the team (:func:`_team_for`).
    """
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    manifest_target = package_target_selection(package)
    if team_split(ctx) is not None:
        inferred = getattr(ctx, "inferred_team", None)
    else:
        # The service stage's command context carries no run split: the same core, and
        # the run's one inference (memoized per command), never legacy (#6616 :100).
        root = getattr(ctx, "project_root", None)
        bare = manifest_target is None and root is not None and not _user_scope(ctx)
        explicit = names if from_flag else None
        inferred = _team_for(Path(root), explicit) if bare else None
    return split_declared_targets(
        manifest_target, names, inferred=inferred, user_scope=_user_scope(ctx)
    )


def team_decision(ctx, decision: EffectiveTargetDecision) -> EffectiveTargetDecision:
    """Deploy the inferred team unless the user chose the targets (#6612, #6616).

    ``--target`` and apm.yml ``targets:`` keep their decision. A saved ``apm config
    target``, auto-detection and the recorded fallback give way to the inferred team
    (the lock's harnesses plus the git-tracked root markers), so a lock-recorded
    harness is never dropped and an untracked folder never joins the team.
    """
    if decision.source in _CHOSEN:
        return decision
    return reteamed(decision, team_split(ctx))


def reteamed(decision: EffectiveTargetDecision, split) -> EffectiveTargetDecision:
    """*decision* replaced by the inferred team when they differ: the one rule
    :func:`team_decision` and the fast path's target set share."""
    if decision.source in _CHOSEN or split is None or split.mode != "inferred":
        return decision
    if not split.team:
        # An empty inferred team is the team (INT #6616 (2)): nothing deploys as the
        # team's; the run's harnesses come from the personal side alone.
        return decision if decision.value is None else EffectiveTargetDecision(None, split.source)
    if set(decision.canonical_targets or ()) == set(split.team):
        return decision
    return EffectiveTargetDecision(list(split.team), split.source)


def inferred_resolution(ctx):
    """The targets of an inferred run whose checkout holds no harness marker, else ``None``.

    The inferred team (possibly empty, e.g. no lock and no tracked folder) is what
    the team deploys; this developer's harnesses deploy next to it. With neither,
    there is nothing to deploy and the caller's "No harness detected" stands.
    """
    from apm_cli.core.target_detection import ResolvedTargets

    split = team_split(ctx)
    if split is None or split.mode != "inferred":
        return None
    if not split.team and not getattr(ctx, "personal_targets", ()):
        return None
    return ResolvedTargets(targets=sorted(split.team), source=split.source, auto_create=True)


def untracked_only_resolution(ctx):
    """An inferred run with an empty team and no personal harness, in a checkout whose
    harness folders detection would find: those folders are untracked, never the team's,
    so nothing deploys as the team's and the lock records no harness row (INT #6616 (2)),
    never detection's set. ``None`` otherwise: with no signal "No harness detected" stands,
    and a new project (no lock anywhere) keeps today's auto-detection (QL), except in CI:
    CI detects no personal harness, so only a stated ``--target`` deploys (D3, targets.md).
    """
    from apm_cli.core.target_detection import ResolvedTargets, detect_signals

    split = team_split(ctx)
    if split is None or split.mode != "inferred" or split.team:
        return None
    if getattr(ctx, "personal_targets", ()) or not detect_signals(ctx.project_root):
        return None
    from apm_cli.core.team_inputs import no_lock_anywhere
    from apm_cli.lens.ci_scope import is_ci

    if no_lock_anywhere(ctx.project_root) and not is_ci():
        return None  # a new project (no team on record) keeps today's auto-detection
    return ResolvedTargets(targets=[], source=split.source, auto_create=True)


def announce_inferred_team(ctx) -> None:
    """Print the one ``[i]`` line about the inferred team, once per clone.

    Silent under ``--dry-run`` and ``apm lock``: neither claims the clone's line. In CI
    only the team line is withheld (a CI clone is fresh each run and shares nothing, so
    it is noise); the uncommitted-harness share hint still prints, since it is the one
    line that says why CI deployed nothing for that harness (D3, targets.md).
    """
    inferred = getattr(ctx, "inferred_team", None)
    logger = getattr(ctx, "logger", None)
    if logger is not None and _previewed_without_inference(ctx):
        logger.info(PREVIEW_UNINFERRED)  # an honest preview: it cannot run git (#6616)
        return
    quiet = getattr(ctx, "dry_run", False) or getattr(ctx, "lockfile_only", False)
    if inferred is None or quiet or logger is None:
        return
    from apm_cli.core.team_inputs import inferred_team_notice, uncommitted_harness_hint
    from apm_cli.install.harness_overlay import _after_commit
    from apm_cli.lens.ci_scope import is_ci

    ci = is_ci()

    def defer(action) -> None:  # the claim persists once the install commits (Law C)
        if not ci:  # a CI clone is fresh each run: it prints the hint, never claims it
            _after_commit(ctx, action)

    team_line = None
    if not ci:  # only the informational team line is CI noise; the D3 hint is not
        team_line = inferred_team_notice(ctx.project_root, inferred, defer=defer)  # claims it
    if _named_by_recorded_fallback(ctx, inferred):
        team_line = None  # one [i] per decision: the fallback line already names this team
    hint = uncommitted_harness_hint(ctx.project_root, inferred, defer=defer)
    for line in (team_line, hint):
        if line:
            logger.info(line)


PREVIEW_UNINFERRED = (
    "The team set is inferred from git at install time; this preview shows the "
    "selection without that inference."
)


def announce_preview_uninferred(ctx) -> None:
    """``--dry-run``'s one ``[i]`` that it previews without the inferred team (#6616)."""
    logger = getattr(ctx, "logger", None)
    if logger is not None and _previewed_without_inference(ctx):
        logger.info(PREVIEW_UNINFERRED)


def _previewed_without_inference(ctx) -> bool:
    """A preview of a git project without apm.yml ``targets:``, said once per command.

    Inference needs git, which a preview never spawns, so the preview names that
    instead of showing another selection silently. Filesystem checks only.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.write_seam import is_previewing
    from apm_cli.models.apm_package import package_target_selection
    from apm_cli.utils.paths import nearest_git_entry

    package = getattr(ctx, "apm_package", None)
    root = getattr(ctx, "project_root", None)
    previewing = is_previewing() or getattr(ctx, "dry_run", False)
    if not previewing or package is None or root is None or _user_scope(ctx):
        return False
    if package_target_selection(package) is not None:
        return False
    if nearest_git_entry(Path(root).resolve()) is None:
        return False
    memo = invocation_memo("preview-uninferred")
    if memo is not None:
        if memo:
            return False
        memo[True] = True
    return True


def _named_by_recorded_fallback(ctx, inferred) -> bool:
    """Whether the run's targets are the lock's recorded fallback for this same team."""
    from apm_cli.core.target_detection import RECORDED_TARGETS_SOURCE

    decision = getattr(ctx, "target_decision", None)
    if getattr(decision, "source", None) != RECORDED_TARGETS_SOURCE:
        return False
    return set(getattr(decision, "canonical_targets", None) or ()) == set(inferred.team)


def _user_scope(ctx) -> bool:
    from apm_cli.core.scope import InstallScope

    return getattr(ctx, "scope", None) is InstallScope.USER
