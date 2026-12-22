"""The personal overlay's view of the service and policy target decisions (#6608).

MCP and LSP never write a shared file for a personal harness, and policy judges
the team's targets plus this run's personal harnesses. Split from
harness_overlay.py (its 1000-line cap); harness_overlay re-exports these names.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from apm_cli.install.overlay_state import in_git_checkout


def team_service_decision(ctx, decision, package):
    """The MCP/LSP target decision without harnesses outside the team set.

    A personal harness never gets a server in a shared MCP or LSP file, so a
    tracked one is never edited for one developer; its own per-user MCP scope
    comes with native local files (X5). A decision naming only harnesses
    outside the team falls back to the team set. Read from the manifest, as
    the service run may not carry the targets phase's context.
    """
    root = getattr(ctx, "project_root", None) or Path.cwd()
    # Outside git there is no overlay: the services keep legacy semantics.
    if decision is None or package is None or not in_git_checkout(root):
        return decision
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.team_split import split_against_team

    value = decision.value
    names = [] if value is None else ([value] if isinstance(value, str) else list(value))
    if "all" in names:
        # Compare expanded harness names, not the sentinel (--target all).
        names = [*(decision.canonical_targets or ()), *(n for n in names if n != "all")]
    # The run's team (declared, or inferred for this run) through its one owner (#6616).
    split = split_against_team(ctx, package, names or None, from_flag=decision.from_flag)
    if split.mode == "inferred" and not names and not split.declared:
        # Nothing stated and an empty team: the services get no runtime, never
        # re-detection, which would give a personal (or, in CI, an untracked) harness a
        # shared MCP file and a team lock row (D4, D3). A new project whose harness is
        # the team's (a tracked marker) has a team set and keeps its services below.
        return EffectiveTargetDecision([], split.source)
    if split.mode == "inferred" and not decision.from_flag and _team_recorded(root, split):
        # Config, detection or a service-only re-resolution gives way to the whole
        # inferred team, possibly an explicit empty set (#6616): never unrestricted. A
        # new project (no lock anywhere, no team) keeps today's auto-detected services.
        # The inference's own source: *names* would read as a --target flag (#6616).
        source = split_against_team(ctx, package, None).source
        return EffectiveTargetDecision(sorted(split.declared or ()), source)
    outside = {*split.outside, *(getattr(ctx, "personal_targets", ()) or ())}
    # A service-only target (intellij) is judged through its primitive profile (copilot,
    # #6608 8eVL): a personal profile never puts its service records in the team lock.
    personal = {name for name in names if name in outside or _profile(name) in outside}
    if split.mode == "legacy" or not personal:
        return decision
    chosen = set(getattr(ctx, "personal_targets", ()) or ())
    personal_only = all(name in chosen or _profile(name) in chosen for name in names)
    if split.mode == "inferred" and (
        not _team_recorded(root, split)
        or (decision.from_flag and not split.declared and not personal_only)
    ):
        # A new project: an explicit --target selects the team (P01). An empty team (an
        # MCP-only lock) has no runtime to fall back to: the stated --target selects the
        # services' runtimes, judged by policy as stated (QL 04:20), unless every stated
        # target is this run's personal harness: those fall back to the team (QL 07:20).
        return decision
    kept = [name for name in names if name not in personal]
    if kept:
        return EffectiveTargetDecision(kept, decision.source)
    if split.mode == "inferred":
        # The team's whole set (--target narrowed only the run), possibly empty, never
        # config or detection again (#6616): no personal harness in a shared file or lock.
        return EffectiveTargetDecision(
            sorted(split.declared or ()), split.source or decision.source
        )
    from apm_cli.core.target_detection import resolve_package_target_decision

    return resolve_package_target_decision(
        root,
        package=package,
        explicit_target=None,
        user_scope=getattr(ctx, "scope", None) is InstallScope.USER,
    )


def service_preflight_decision(ctx):
    """The decision the MCP/LSP preflights judge: the service write's own projection.

    Projected once per target decision, so the collision and projected-write
    preflights reach the destinations the service write uses (#6608 C3d).
    """
    decision = ctx.target_decision
    memo = getattr(ctx, "_service_preflight_decision", None)
    if isinstance(memo, tuple) and memo[0] is decision:
        return memo[1]
    projected = team_service_decision(ctx, decision, getattr(ctx, "apm_package", None))
    ctx._service_preflight_decision = (decision, projected)
    return projected


def _profile(name: str) -> str:
    """The primitive profile *name* deploys with (itself for a harness target)."""
    from apm_cli.core.target_catalog import get_target_capability

    try:
        return get_target_capability(name).primitive_profile or name
    except (KeyError, ValueError):
        return name


def policy_decision(ctx, decision):
    """The target decision policy judges: the team's plus this run's personal harnesses."""
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    if not personal:
        return decision
    from apm_cli.core.target_detection import EffectiveTargetDecision

    value = decision.value if decision is not None else None
    team = [] if value is None else ([value] if isinstance(value, str) else list(value))
    names = [*team, *(name for name in personal if name not in team)]
    if _declares_services(ctx):
        # The MCP/LSP write may fall back to the team set: policy judges where it lands
        # (#6608 FPpH4). cost: one projection, only for a personal run with services.
        service = service_preflight_decision(ctx)
        landed = (service.canonical_targets or ()) if service is not None else ()
        names += [name for name in landed if name not in names]
    return EffectiveTargetDecision(names, decision.source if decision else "personal")


def _declares_services(ctx) -> bool:
    """Whether this run writes MCP or LSP config: the manifest declares a server, or the
    lock already records one."""
    return bool(_judged_names(ctx))


def _judged_names(ctx) -> set:
    """The servers the target policy check knows of: the root manifest's and the lock's."""
    package, lock = getattr(ctx, "apm_package", None), getattr(ctx, "existing_lockfile", None)
    names = {
        *(getattr(lock, "mcp_servers", None) or ()),
        *(getattr(lock, "lsp_servers", None) or ()),
    }
    for reader in ("get_all_mcp_dependencies", "get_lsp_dependencies"):
        declared = getattr(package, reader, None)  # a stand-in without it declares none
        names.update(getattr(dep, "name", dep) for dep in (declared() if declared else ()))
    return names


def is_personal_target(ctx, name: str) -> bool:
    """Whether *name* is a personal (non-team) target of this install run."""
    return name in (getattr(ctx, "personal_targets", ()) or ())


_JUDGED = "policy-judged-service-writes"


def publish_judged_services(ctx, targets) -> None:
    """Record the (server, target) pairs the target policy judged for a personal run.

    The service stage writes a server only to a judged pair (#6608 FPpH4): one a
    dependency's manifest declares is unknown here on a first install.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_JUDGED)
    if memo is None or not getattr(ctx, "personal_targets", None):
        return
    names = _judged_names(ctx)
    memo["pairs"] = frozenset((name, target) for name in names for target in targets or ())


def judged_service_writes(dependencies, decision, logger, kind: str):
    """*dependencies* without a server whose landing the target policy never judged.

    Unchanged unless the policy check published its pairs. Each dropped *kind*
    server gets one warning and is not written; a run whose apm.yml or lock
    names it judges it.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_JUDGED)
    pairs = memo.get("pairs") if memo is not None else None
    if pairs is None or not dependencies:
        return dependencies
    landing = tuple((decision.canonical_targets or ()) if decision is not None else ())
    kept = []
    for dep in dependencies:
        name = getattr(dep, "name", dep)
        # cost: one set lookup per server write.
        if all((name, target) in pairs for target in landing):
            kept.append(dep)
        elif logger is not None:
            logger.warning_once(
                f"Skipped {kind} server '{name}': the org target policy did not judge its "
                f"target ({', '.join(landing)}); declare it in apm.yml so the policy judges it"
            )
    return kept


def team_service_runtime(runtime: str | None, before, after, logger=None) -> str | None:
    """The ``--runtime`` filter for the team's services (#6865 install.py:1200).

    A runtime naming a personal harness the team projection removed (``--target claude
    --runtime claude`` with team copilot) filters nothing: the services land on the
    team's harnesses exactly as with ``--target claude`` alone, and *logger* says so.
    """
    if runtime is None or before is None or after is None or after is before:
        return runtime
    removed = set(before.canonical_targets or ()) - set(after.canonical_targets or ())
    # A service-only runtime (intellij) is judged through its primitive profile (copilot),
    # as team_service_decision judges it (Copilot overlay_services:185).
    if runtime not in removed and _profile(runtime) not in removed:
        return runtime
    if logger is not None:
        team = ", ".join(after.canonical_targets or ())
        logger.progress(
            f"--runtime {runtime} is your personal harness; team services follow the "
            f"team targets ({team})"
        )
    return None


def _team_recorded(root: Path, split) -> bool:
    """Whether the inferred team is on record: it names a harness, or a lock exists."""
    from apm_cli.core.team_inputs import no_lock_anywhere

    return bool(split.declared) or not no_lock_anywhere(root)


def judge_unjudged_service_targets(ctx, decision, *, writes: bool) -> None:
    """Judge where the services land when no target check published a judgment (#6865).

    A services-only install runs no pipeline, and a personal ``--target`` lands the
    team's services elsewhere (copilot), so ``compilation.target`` is judged here
    through the same check, on the landing targets: a block refuses before any write.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_JUDGED)
    landing = tuple((decision.canonical_targets or ()) if decision is not None else ())
    judged = memo.get("judged", frozenset()) if memo is not None else frozenset()
    if not writes or set(landing) <= judged or (memo is not None and "pairs" in memo):
        return
    from apm_cli.core.scope import get_deploy_root, is_user_scope, manifest_root
    from apm_cli.policy.compilation_target import _check_compilation_target
    from apm_cli.policy.install_preflight import emit_check_violations, enforced_entry_policy

    user_scope = is_user_scope(ctx.scope)
    root = manifest_root(get_deploy_root(ctx.scope), user_scope=user_scope)
    policy = enforced_entry_policy(root, no_policy=ctx.no_policy)
    if policy is None:
        return
    check = _check_compilation_target(
        decision.canonical_targets, policy.compilation, source="service targets"
    )
    if check.passed:
        return
    severity = "block" if policy.enforcement == "block" else "warn"
    emit_check_violations(ctx.logger, check, severity=severity, source=None)
    if severity == "block":
        from apm_cli.install.errors import InstallFailureAlreadyRendered

        ctx.logger.render_summary()
        raise InstallFailureAlreadyRendered("Install blocked by org policy (compilation target)")


def note_judged_targets(targets) -> None:
    """Record the targets the pipeline's target check judged this command."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_JUDGED)
    if memo is not None:
        memo["judged"] = frozenset(memo.get("judged", ())) | frozenset(targets or ())


def team_read_roots(team: Iterable[str]) -> frozenset[str]:
    """Project folders any team harness reads: its own root and its skill root."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: set[str] = set()
    for name in team:
        target = KNOWN_TARGETS[name]
        if target.root_dir:
            roots.add(target.root_dir.rstrip("/"))
        skills = target.primitives.get("skills")
        deploy_root = getattr(skills, "deploy_root", None) if skills is not None else None
        if deploy_root:
            roots.add(deploy_root.rstrip("/"))
    return frozenset(roots)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def run_target_names(
    scope: Any, apm_package: Any, cli_target: Any
) -> tuple[frozenset[str], frozenset[str]]:
    """``(deploy target names, the Claude reach)``: the reach is :func:`_reaches_claude`'s.

    Asked once per command for the same manifest and --target: the declared-route gate
    and its preflight read one answer."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("install.overlay_services.run_target_names")
    key = (str(scope), str(getattr(apm_package, "package_path", "")), repr(cli_target))
    if memo is not None and key in memo:
        return memo[key]
    deployed: set[str] = set()
    reached = _reaches_claude(scope, apm_package, cli_target, deployed)
    if memo is not None:
        memo[key] = (frozenset(deployed), reached)
    return frozenset(deployed), reached


def _reaches_claude(
    scope: Any, apm_package: Any, cli_target: Any, deployed: set | None = None
) -> frozenset[str]:
    """The run's deploy target names (with Claude) when it deploys to Claude or its MCP
    services write Claude's servers, else empty: the deploy targets, and the MCP write set
    its one owner resolves (team_service_decision, which may fall back to the team set for a
    personal --target). *deployed* receives the deploy target names either way."""
    from types import SimpleNamespace

    from apm_cli.core.scope import get_deploy_root, is_user_scope
    from apm_cli.core.target_detection import resolve_package_target_decision
    from apm_cli.integration.targets import resolve_targets
    from apm_cli.native_plugins.scopes import CLAUDE
    from apm_cli.utils.path_security import PathTraversalError

    root, global_ = get_deploy_root(scope), is_user_scope(scope)
    try:
        decision = resolve_package_target_decision(  # the manifest the caller loaded
            root,
            package=apm_package,
            explicit_target=cli_target or None,
            user_scope=global_,
            auto_detect=False,
            create_config=False,
        )
        deploys = resolve_targets(root, global_, decision.value, create_config=False)
        writes = team_service_decision(SimpleNamespace(project_root=root), decision, apm_package)
    except PathTraversalError:
        raise  # an unusable harness home (a relative CODEX_HOME): the install's own refusal
    except Exception:
        return frozenset()  # the pipeline names an unreadable manifest
    names = {getattr(target, "name", None) for target in deploys}
    if deployed is not None:
        deployed.update(names - {None})
    if CLAUDE in names or CLAUDE in _decision_names(writes):
        return frozenset({*names, CLAUDE} - {None})
    return frozenset()


def _decision_names(decision: Any) -> set[str]:
    """The harness names a target decision resolves to (none for an empty decision)."""
    if decision is None:
        return set()
    canonical = getattr(decision, "canonical_targets", None)
    if canonical:
        return set(canonical)
    value = decision.value
    return set() if value is None else ({value} if isinstance(value, str) else set(value))
