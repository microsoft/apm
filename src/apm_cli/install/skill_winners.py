"""One owner for same-name skills across packages: the shallowest declaration wins (#5832).

Install, audit replay and uninstall reintegration each gather the skill names
every package would EFFECTIVELY deploy (after ``--skill`` subsets and target
pairing), then call :func:`select_skill_winners` once, before any skill folder
is written. Every deploy folder consumes the result; none decides on its own.

The key is the resolver's own (``depth``, node id), the order
``apm_resolver._select_dependency_winners`` uses for dependencies, so a
package the user declared never loses to a transitive one, and an equal-depth
collision resolves by id. Claims a run does not integrate (a retained lock
owner) take part with their recorded depth and id, so a targeted or cached run
never hands a name to a deeper package.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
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

    winners: Mapping[str, str] = field(default_factory=dict)
    # name -> the packages that also claimed it, in rank order.
    shadowed: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def loses(self, dep_key: str | None, name: str) -> bool:
        """Whether *dep_key* must not write skill *name* (another package wins it)."""
        winner = self.winners.get(name)
        return winner is not None and dep_key is not None and winner != dep_key

    def winner_of(self, name: str) -> str | None:
        """The package that deploys skill *name*, when another package also claimed it."""
        return self.winners.get(name) if name in self.shadowed else None


NO_COLLISIONS = SkillWinners()

#: ``SkillIntegrator.SHARED_PATH_RULE``: a skill another package also ships is
#: deployed from the shallowest declaration (ties by node id).
SHALLOWEST_WINS = "shallowest-declaration-wins"


def node_id(dependency_ref) -> str:
    """The resolver's node id for *dependency_ref* (``DependencyNode.get_id``)."""
    key = dependency_ref.get_unique_key()
    return f"{key}#{dependency_ref.reference}" if dependency_ref.reference else key


@contextmanager
def use_winners(skill_integrator, winners: SkillWinners) -> Iterator[None]:
    """Give every skill write site of *skill_integrator* one decision for this loop."""
    previous = getattr(skill_integrator, "skill_winners", NO_COLLISIONS)
    skill_integrator.skill_winners = winners
    try:
        yield
    finally:
        skill_integrator.skill_winners = previous


def select_skill_winners(claims: Iterable[SkillClaim]) -> SkillWinners:
    """Pick, once, the package that deploys each skill name more than one package claims.

    Claims are ranked by (depth, node id); the first claim of a name wins it.
    A package that claims the same name twice (two routes to one folder) does
    not collide with itself.
    """
    ordered = sorted(claims, key=lambda claim: (claim.depth, claim.node_id))
    first: dict[str, str] = {}
    others: dict[str, list[str]] = {}
    for claim in ordered:
        for name in sorted(claim.names):
            winner = first.setdefault(name, claim.dep_key)
            if winner != claim.dep_key and claim.dep_key not in others.get(name, ()):
                others.setdefault(name, []).append(claim.dep_key)
    if not others:
        return NO_COLLISIONS
    return SkillWinners(
        winners=MappingProxyType({name: first[name] for name in others}),
        shadowed=MappingProxyType({name: tuple(keys) for name, keys in sorted(others.items())}),
    )


def effective_skill_names(
    package_info,
    *,
    selected: Iterable[str] | None = None,
    skill_pairing=None,
    target_names: tuple[str, ...] = (),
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

    selection = selected_skill_sources(package_info)
    if selection.route == "none":
        return frozenset()
    names: set[str] = set()
    if selection.route == "native":
        names.add(promoted_skill_name(package_info.install_path.name))
    name_filter = SkillIntegrator._paired_name_filter(
        None if selected is None else frozenset(selected), skill_pairing, target_names
    )
    for source in selection.children.values():
        if not (source / "SKILL.md").is_file():
            continue
        if name_filter is not None and source.name not in name_filter:
            continue
        names.add(promoted_skill_name(source.name))
    return frozenset(names)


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


def _retained_claims(lockfile, integrated: set[str]) -> list[SkillClaim]:
    """Skill folders a lock row owns for a package this run does not integrate."""
    claims = []
    for key, row in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == "." or key in integrated:
            continue
        names = frozenset(
            parts[-1]
            for value in row.deployed_files or ()
            if len(parts := value.rstrip("/").split("/")) >= 2 and parts[-2] == "skills"
        )
        if names:
            ref = row.to_dependency_ref()
            claims.append(SkillClaim(key, row.depth or 1, node_id(ref), names))
    return claims


def install_skill_winners(ctx, materialized, deployment_plans) -> SkillWinners:
    """Decide every contested skill name of an install run, once, before its first write.

    The decision is handed to the run's skill integrator; every skill write
    site consumes it (:func:`keep_won_skills`).
    """
    ranks = _graph_ranks(getattr(ctx, "dependency_graph", None))
    target_names = tuple(target.name for target in ctx.targets or ())
    claims: list[SkillClaim] = []
    integrated: set[str] = set()
    for source, materialization in materialized:
        info = getattr(materialization, "package_info", None)
        dep_ref = getattr(source, "dep_ref", None)
        if info is None or dep_ref is None:
            continue
        key = dep_ref.get_unique_key()
        integrated.add(key)
        depth, nid = ranks.get(key, (1, node_id(dep_ref)))
        plan = deployment_plans.get(key)
        selected = getattr(getattr(plan, "source_plan", None), "selected_skill_names", None)
        names = effective_skill_names(info, selected=selected, target_names=target_names)
        claims.append(SkillClaim(key, depth, nid, names))
    claims += _retained_claims(getattr(ctx, "existing_lockfile", None), integrated)
    winners = select_skill_winners(claims)
    ctx.integrators["skill"].skill_winners = winners
    return winners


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
            diagnostics.warn_once(
                f"Skill '{name}' not deployed: '{winners.winners[name]}' also ships it and "
                "wins (shallowest declaration, then dependency id)",
                package=key,
                key=f"shadowed-skill:{name}",
            )
    if native_lost:
        return SkillSourceSelection("none", None, {})
    return SkillSourceSelection(selection.route, selection.native_root, kept)
