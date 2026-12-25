"""The personal overlay's view of the service and policy target decisions (#6608).

MCP and LSP never write a shared file for a personal harness, and policy judges
the team's targets plus this run's personal harnesses. Split from
harness_overlay.py (its 1000-line cap); harness_overlay re-exports these names.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state import in_git_checkout


def team_service_decision(ctx, decision, package, *, exact: bool = False):
    """The MCP/LSP target decision without harnesses outside the team set.

    A personal harness never gets a server in a shared MCP or LSP file, so a
    tracked one is never edited for one developer; its own per-user MCP scope
    comes with native local files (X5). A decision naming only harnesses
    outside the team falls back to the team set. Read from the manifest, as
    the service run may not carry the targets phase's context. *exact* is the MCP
    write's projection: an explicit list of personal harnesses alone gets none (#7278).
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
    if kept or (exact and decision.from_flag):
        # An explicit MCP list is exact (#7278): its team harnesses get the servers, and a
        # list of personal harnesses alone gets none, never the team's set instead.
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


def service_preflight_decision(ctx, *, exact: bool = False):
    """The decision the MCP/LSP preflights judge: the service write's own projection.

    Projected once per target decision, so the collision and projected-write
    preflights reach the destinations the service write uses (#6608 C3d). An MCP
    preflight passes *exact*, as the MCP write projects (#7278).
    """
    decision = ctx.target_decision
    memo = getattr(ctx, "_service_preflight_decision", None)
    if not (isinstance(memo, tuple) and memo[0] is decision):
        memo = (decision, {})
        ctx._service_preflight_decision = memo
    if exact not in memo[1]:
        package = getattr(ctx, "apm_package", None)
        memo[1][exact] = mcp_service_decision(ctx, decision, package, exact)
    return memo[1][exact]


def mcp_service_decision(ctx, decision, package, exact: bool = True, team=None):
    """The MCP write's projection: :func:`team_service_decision` with an exact list.

    Only a --target list projects differently; any other decision is the team's,
    *team* when the caller already projected it.
    """
    if exact and decision is not None and decision.from_flag:
        return team_service_decision(ctx, decision, package, exact=True)
    return team if team is not None else team_service_decision(ctx, decision, package)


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


def personal_only_projection(decision) -> bool:
    """Whether an explicit --target list lost every harness to the team projection (#7278).

    The MCP list is exact, so its personal harnesses get no MCP server: the MCP write
    keeps the recorded state instead. LSP keeps the team projection.
    """
    return decision is not None and decision.from_flag and decision.value == []


_SKIPPED_SERVICES_MEMO = "personal-only-skipped-services"


def keep_personal_only_mcp_state(decision, lock_path, logger, recorded) -> bool:
    """Keep the recorded MCP state for a personal-only list; whether it applied (#7278).

    The list writes no MCP config, so every recorded server, baseline, claim and
    receipt stays as it is (lock == deployed, I1). *recorded* is ``(servers, configs,
    target_servers, provenance, native_hashes, current_view)`` as the run read them;
    ``target_servers`` is ``None`` when the lock recorded no ownership, which stays
    absent so legacy adoption still applies. A declared server it skips is noted for
    :func:`personal_mcp_skipped`.
    """
    if not personal_only_projection(decision):
        return False
    servers, configs, target_servers, provenance, native_hashes, view = recorded
    if getattr(view, "configs", None):
        from apm_cli.core.invocation_memo import invocation_memo

        memo = invocation_memo(_SKIPPED_SERVICES_MEMO)
        if memo is not None:
            memo["mcp"] = True
    if servers:
        from apm_cli.integration.mcp_integrator import MCPIntegrator

        MCPIntegrator.update_lockfile(
            servers,
            lock_path,
            mcp_configs=configs,
            mcp_target_servers=target_servers,
            mcp_config_provenance=provenance,
            native_hashes=native_hashes,
            logger=logger,
            fail_on_write_error=True,
        )
    return True


def personal_mcp_skipped() -> bool:
    """Whether this command's personal-only list skipped a declared MCP server."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_SKIPPED_SERVICES_MEMO)
    return bool(memo and memo.get("mcp"))


def name_personal_service_targets(before, after, logger, *, writes: bool) -> None:
    """Name once the harnesses an explicit list loses to the MCP projection (#7278).

    Their MCP servers are written nowhere; ``apm targets add`` makes them team
    harnesses, which the next install configures.
    """
    if not writes or logger is None or before is None or after is None or after is before:
        return
    if not before.from_flag:
        return
    removed = [
        n for n in before.canonical_targets or () if n not in (after.canonical_targets or ())
    ]
    if not removed:
        return
    names = ", ".join(removed)
    one = len(removed) == 1
    logger.progress(
        f"MCP servers go only to the project's targets; {names} "
        f"{'is not one of them' if one else 'are not among them'}. To include "
        f"{'it' if one else 'them'}, run 'apm targets add {' '.join(removed)}'."
    )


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
