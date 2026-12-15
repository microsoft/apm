"""One owner for same-name skills across packages: the shallowest declaration wins (#5832).

Install, audit replay and uninstall reintegration each gather the skill names
every package would EFFECTIVELY deploy (after ``--skill`` subsets and target
pairing), then call :func:`select_skill_winners` once, before any skill folder
is written. Every deploy folder consumes the result; none decides on its own.

The key is the resolver's depth, so a package the user declared never loses
to a transitive one. Packages tied at the shallowest depth keep the documented
last-installed-wins behaviour: the selector decides nothing between them, it
only drops every deeper claim. Claims a run does not integrate (a retained
lock owner) take part with their recorded depth, so a targeted or cached run
never hands a name to a deeper package.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType


@dataclass(frozen=True)
class SkillClaim:
    """The skill names one package would deploy this run, with its resolver rank."""

    dep_key: str
    depth: int
    node_id: str
    names: frozenset[str]


@dataclass(frozen=True)
class SkillWinners:
    """The one decision for every contested skill name, consumed by every folder."""

    # name -> the one shallowest package, when a single package is shallowest.
    winners: Mapping[str, str] = field(default_factory=dict)
    # name -> the deeper packages that also claimed it, in rank order; they never write it.
    shadowed: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # name -> the packages tied at the shallowest depth; the last installed writes it.
    tied: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def loses(self, dep_key: str | None, name: str) -> bool:
        """Whether *dep_key* must not write skill *name* (a shallower package claims it)."""
        return dep_key is not None and dep_key in self.shadowed.get(name, ())

    def winner_of(self, name: str) -> str | None:
        """The one package that deploys skill *name* over deeper claims, if a single one does."""
        return self.winners.get(name) if name in self.shadowed else None

    def shallower_of(self, name: str) -> tuple[str, ...]:
        """The packages a shadowed claim of *name* loses to: the winner, or the tied ones."""
        winner = self.winners.get(name)
        return (winner,) if winner is not None else self.tied.get(name, ())


NO_COLLISIONS = SkillWinners()

#: The depth of a claim neither the resolved graph nor the lock ranks: after every
#: known depth, so an unranked package never passes for a declared one.
UNRANKED_DEPTH = 1 << 30

#: ``SkillIntegrator.SHARED_PATH_RULE``: a skill another package also ships is
#: deployed from the shallowest declaration; at equal depth the last installed wins.
SHALLOWEST_WINS = "shallowest-declaration-wins"


def node_id(dependency_ref) -> str:
    """The resolver's node id for *dependency_ref* (``DependencyNode.get_id``)."""
    key = dependency_ref.get_unique_key()
    return f"{key}#{dependency_ref.reference}" if dependency_ref.reference else key


def select_skill_winners(claims: Iterable[SkillClaim]) -> SkillWinners:
    """Pick, once, which packages may deploy each skill name more than one package claims.

    Every claim deeper than a name's shallowest claim loses it. A single
    shallowest claim wins it; several tied at that depth are left to the
    documented last-installed-wins write (no decision between them). A package
    that claims the same name twice (two routes to one folder) does not
    collide with itself.
    """
    ordered = sorted(claims, key=lambda claim: (claim.depth, claim.node_id))
    by_name: dict[str, list[tuple[int, str]]] = {}
    for claim in ordered:
        for name in claim.names:
            entries = by_name.setdefault(name, [])
            if all(key != claim.dep_key for _, key in entries):
                entries.append((claim.depth, claim.dep_key))
    winners: dict[str, str] = {}
    shadowed: dict[str, tuple[str, ...]] = {}
    tied: dict[str, tuple[str, ...]] = {}
    for name, entries in sorted(by_name.items()):
        shallowest = entries[0][0]
        top = tuple(key for depth, key in entries if depth == shallowest)
        deeper = tuple(key for depth, key in entries if depth != shallowest)
        if len(top) > 1:
            tied[name] = top
        if not deeper:
            continue
        shadowed[name] = deeper
        if len(top) == 1:
            winners[name] = top[0]
    if not shadowed and not tied:
        return NO_COLLISIONS
    return SkillWinners(
        winners=MappingProxyType(winners),
        shadowed=MappingProxyType(shadowed),
        tied=MappingProxyType(tied),
    )


def effective_skill_names(
    package_info,
    *,
    selected: Iterable[str] | None = None,
    skill_pairing=None,
    target_names: tuple[str, ...] = (),
    source_selection=None,
) -> frozenset[str]:
    """The skill folder names *package_info* would deploy, as its write sites name them.

    *selected* is the source plan's selected skill names (``None``: all);
    *skill_pairing* and *target_names* narrow them per target as deployment
    does, and a name any target receives counts. A native skill claims its own
    folder name and the sub-skills it promotes.
    """
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.skill_preflight import selected_skill_sources

    selection = (
        source_selection if source_selection is not None else selected_skill_sources(package_info)
    )
    if selection.route == "none":
        return frozenset()
    names: set[str] = set()
    if selection.route == "native":
        names.add(promoted_skill_name(package_info.install_path.name))
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    # Persisted selections (``["*"]``, ``nested/review``) match as deployment does.
    tokens = None if selected is None else skill_subset_filter_tokens(selected)
    name_filter = SkillIntegrator._paired_name_filter(
        None if tokens is None else frozenset(tokens), skill_pairing, target_names
    )
    # Every listed source holds a SKILL.md (each listing route checks it), so no second stat.
    for source in selection.children.values():
        if name_filter is not None and source.name not in name_filter:
            continue
        names.add(promoted_skill_name(source.name))
    return frozenset(names)


def locked_depth(lockfile, key: str) -> int:
    """*key*'s recorded depth, or :data:`UNRANKED_DEPTH` when the lock holds no row for it."""
    row = lockfile.get_dependency(key) if lockfile is not None else None
    return row.depth if row is not None and row.depth else UNRANKED_DEPTH


def _graph_ranks(dependency_graph) -> dict[str, tuple[int, str]]:
    """Each dependency key's resolver rank: its shallowest node's (depth, node id)."""
    tree = getattr(dependency_graph, "dependency_tree", None)
    if tree is None:
        return {}
    from apm_cli.deps.apm_resolver import _select_dependency_winners

    ordered, _winners = _select_dependency_winners(
        node for node in tree.nodes.values() if node.depth >= 1
    )
    ranks: dict[str, tuple[int, str]] = {}
    for node in ordered:
        ranks.setdefault(node.dependency_ref.get_unique_key(), (node.depth, node.get_id()))
    return ranks


def _retained_claims(lockfile, integrated: set[str], ranks) -> list[SkillClaim]:
    """Skill folders a lock row owns for a package the graph keeps but this run does not integrate.

    A row the resolved graph no longer holds is leaving (an orphan, a replaced
    source); it claims nothing.
    """
    from apm_cli.integration.targets import skills_root_prefixes

    claims = []
    roots = None
    for key, row in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == "." or key in integrated or key not in ranks:
            continue
        if roots is None:
            roots = skills_root_prefixes()
        names: set[str] = set()
        for value in row.deployed_files or ():
            parent, _, name = value.rstrip("/").rpartition("/")
            # Keep legacy and dynamic .../skills/<name> claims alongside registered roots.
            if parent in roots or parent.rsplit("/", 1)[-1] == "skills":
                names.add(name)
        if names:
            depth, nid = ranks[key]
            claims.append(SkillClaim(key, depth, nid, frozenset(names)))
    return claims


def source_memo_key(package_info) -> tuple[str, str, str] | None:
    """The per-run memo key of *package_info*'s skill sources: its materialization.

    The dependency, package type and install path as materialized (no
    realpath), so keying costs no I/O.
    """
    dep_ref = getattr(package_info, "dependency_ref", None)
    path = getattr(package_info, "install_path", None)
    if dep_ref is None or path is None:
        return None
    return dep_ref.get_unique_key(), str(getattr(package_info, "package_type", None)), str(path)


def selected_route_sources(selection, package_info, skill_subset):
    """*selection* as the skill write deploys it: a walked bundle lists the selected paths.

    A walked bundle's implicit listing leaves out skills a ``skills:`` path
    selects explicitly; the decision and the write both use this narrowed one.
    """
    from copy import copy
    from dataclasses import replace

    from apm_cli.integration.skill_discovery import resolved_skill_paths, walks_bundle

    if selection.route != "bundle" or not skill_subset or not walks_bundle(package_info):
        return selection
    resolved = copy(package_info)
    resolved.install_path = Path(package_info.install_path).resolve()
    paths = resolved_skill_paths(resolved.install_path, skill_subset, resolved)
    return replace(selection, children=paths)


def decided_skill_sources(skill_integrator, package_info, skill_subset=None):
    """List *package_info*'s skill sources once per run and keep them for the write.

    The decision and the integrator read the same ``SkillSourceSelection``
    (one listing per package per run), so a source that changes between the
    decision and the write cannot split them. The memo lives on one
    integrator instance and is reset with each decision.
    """
    from apm_cli.integration.skill_preflight import selected_skill_sources

    key = source_memo_key(package_info)
    memo = skill_integrator.skill_source_memo
    if key is not None and key in memo:
        return memo[key]
    selection = selected_route_sources(
        selected_skill_sources(package_info), package_info, skill_subset
    )
    if key is not None:
        memo[key] = selection
    return selection


def memoized_skill_sources(skill_integrator, package_info):
    """The listing this run's same-name decision made for *package_info*, else ``None``.

    Read-only: a consumer with no decision this run lists for itself, as before.
    """
    memo = getattr(skill_integrator, "skill_source_memo", None) or {}
    return memo.get(source_memo_key(package_info))


def skill_target_names(targets, native: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """The names of *targets* a package deploys skills to: skill-capable, not loaded natively.

    An empty result means the package writes no skill folder, so it claims none.
    """
    return tuple(
        target.name
        for target in targets or ()
        if target.name not in native and target.supports("skills")
    )


def plan_skill_target_names(plan) -> tuple[str, ...]:
    """The skill targets an install deployment *plan* authorizes; none without a plan."""
    return () if plan is None else skill_target_names(plan.projection_targets)


def install_skill_winners(
    ctx, materialized, deployment_plans, skill_pairings=None, skill_subsets=None
) -> SkillWinners:
    """Decide every contested skill name of an install run, once, before its first write.

    The decision is handed to the run's skill integrator; every skill write
    site consumes it (:func:`keep_won_skills`). A package claims only the names
    its deployment plan writes: its effective skill targets and target pairing
    (*skill_pairings*, by dependency key), as deployment narrows them.
    """
    ranks = _graph_ranks(getattr(ctx, "dependency_graph", None))
    lockfile = getattr(ctx, "existing_lockfile", None)
    skill_pairings = skill_pairings or {}
    skill_subsets = skill_subsets or {}
    skill_integrator = ctx.integrators["skill"]
    skill_integrator.skill_source_memo = {}
    claims: list[SkillClaim] = []
    integrated: dict[str, None] = {}  # in integration (write) order
    for source, materialization in materialized:
        info = getattr(materialization, "package_info", None)
        dep_ref = getattr(source, "dep_ref", None)
        if info is None or dep_ref is None:
            continue
        key = dep_ref.get_unique_key()
        integrated[key] = None
        depth, nid = ranks.get(key) or (locked_depth(lockfile, key), node_id(dep_ref))
        plan = deployment_plans.get(key)
        target_names = plan_skill_target_names(plan)
        if not target_names:
            continue  # deploys no skill this run, so shadows nothing
        selected = getattr(plan.source_plan, "selected_skill_names", None)
        names = effective_skill_names(
            info,
            selected=selected,
            skill_pairing=skill_pairings.get(key),
            target_names=target_names,
            source_selection=decided_skill_sources(skill_integrator, info, skill_subsets.get(key)),
        )
        claims.append(SkillClaim(key, depth, nid, names))
    claims += _retained_claims(lockfile, set(integrated), ranks)
    winners = select_skill_winners(claims)
    skill_integrator.skill_winners = winners
    _warn_equal_depth_ties(winners, list(integrated), getattr(ctx, "diagnostics", None))
    return winners


def _warn_equal_depth_ties(winners: SkillWinners, write_order: list[str], diagnostics) -> None:
    """Name each equal-depth collision, today's last-installed winner and the open rule (#6300).

    Output only: the last package this run integrates writes the skill, as before.
    """
    if diagnostics is None:
        return
    for name, tied in sorted(winners.tied.items()):
        writing = [key for key in write_order if key in tied]
        if not writing:
            continue  # no tied package writes this run
        packages = "', '".join(tied)
        diagnostics.warn(
            f"Skill '{name}' is shipped by '{packages}' at the same depth; '{writing[-1]}' "
            "wins today because it is installed last. This rule may change in a future release; "
            "see #6300."
        )


def keep_won_skills(skill_integrator, package_info, selection, diagnostics):
    """Drop from *selection* every skill name another package wins; name each once.

    The one consumer of the decision inside the skill integrator: every route
    (native, bundle, promoted sub-skills) deploys from the returned selection.
    """
    winners = getattr(skill_integrator, "skill_winners", NO_COLLISIONS)
    dep_ref = getattr(package_info, "dependency_ref", None)
    if not winners.shadowed or dep_ref is None:
        return selection
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_preflight import SkillSourceSelection

    key = dep_ref.get_unique_key()
    kept = {
        name: source
        for name, source in selection.children.items()
        if not winners.loses(key, promoted_skill_name(source.name))
    }
    lost = {promoted_skill_name(source.name) for source in selection.children.values()} - {
        promoted_skill_name(source.name) for source in kept.values()
    }
    native_lost = selection.route == "native" and winners.loses(
        key, promoted_skill_name(package_info.install_path.name)
    )
    if native_lost:
        lost.add(promoted_skill_name(package_info.install_path.name))
    for name in sorted(lost):
        if diagnostics is not None:
            shallower = "', '".join(winners.shallower_of(name))
            diagnostics.warn_once(
                f"Skill '{name}' not deployed: '{shallower}' also ships it, declared at a "
                "shallower depth, and wins",
                package=key,
                key=f"shadowed-skill:{name}",
            )
    if native_lost:
        # Only the root is contested: its uncontested children still deploy.
        return SkillSourceSelection("subskills" if kept else "none", None, kept)
    return SkillSourceSelection(selection.route, selection.native_root, kept)
