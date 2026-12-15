"""One owner for same-name skills across packages: the shallowest, then first declared, wins.

Install, audit replay and uninstall reintegration each gather the skill names
every package would EFFECTIVELY deploy (after ``--skill`` subsets and target
pairing), then call :func:`select_skill_winners` once, before any skill folder
is written. Every deploy folder consumes the result; none decides on its own.

The key is the resolver's depth, so a package the user declared never loses
to a transitive one (#5832). Packages tied at the shallowest depth are ranked
in manifest declaration order (direct first, transitive in lockfile order) and
the first declared wins (OpenAPM req-pr-003, #6300); the others never write the
name. Claims a run does not integrate (a retained lock owner) take part with
their recorded depth, so a targeted or cached run never hands a name to a
deeper package.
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
    # Tie rank (#6300): the manifest index, then the lockfile's (depth, repo_url) order.
    order: int = 1 << 30


@dataclass(frozen=True)
class SkillWinners:
    """The one decision for every contested skill name, consumed by every folder."""

    # name -> the one shallowest package, when a single package is shallowest.
    winners: Mapping[str, str] = field(default_factory=dict)
    # name -> the deeper packages that also claimed it, in rank order; they never write it.
    shadowed: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # name -> the packages tied at the shallowest depth, first declared first; it writes it.
    tied: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def loses(self, dep_key: str | None, name: str) -> bool:
        """Whether *dep_key* must not write skill *name* (a shallower package claims it)."""
        return dep_key is not None and dep_key in self.shadowed.get(name, ())

    def winner_of(self, name: str) -> str | None:
        """The one package that owns skill *name*'s shared paths: over deeper claims, or
        the first declared among equal-depth ones (#6300)."""
        return self.winners.get(name) if name in self.shadowed or name in self.tied else None

    def shallower_of(self, name: str) -> tuple[str, ...]:
        """The packages a deeper claim of *name* loses to: the tied ones, or the winner."""
        tied = self.tied.get(name)
        if tied:
            return tied
        winner = self.winners.get(name)
        return (winner,) if winner is not None else ()

    def tie_loser(self, dep_key: str | None, name: str) -> bool:
        """Whether *dep_key* loses *name* to a package declared first at the same depth."""
        return dep_key is not None and dep_key in self.tied.get(name, ())[1:]


NO_COLLISIONS = SkillWinners()

#: The depth of a claim neither the resolved graph nor the lock ranks: after every
#: known depth, so an unranked package never passes for a declared one.
UNRANKED_DEPTH = 1 << 30

#: ``SkillIntegrator.SHARED_PATH_RULE``: a skill another package also ships is
#: deployed from the shallowest declaration; at equal depth the first declared wins.
SHALLOWEST_WINS = "shallowest-declaration-wins"


def declaration_order(manifest_dependencies, lockfile=None, resolved=()) -> dict[str, int]:
    """Each package's rank in an equal-depth tie (#6300), for install, replay and uninstall.

    A directly declared dependency ranks by its manifest index (dev after prod); a
    marketplace declaration ranks under the coordinate it resolved to (the resolved
    graph's label, else the lock's recorded association). Every other package ranks
    after them in the lockfile's canonical ``(depth, repo_url)`` order. *resolved*
    holds ``(key, depth, repo_url, label)`` for the packages a resolved graph holds.
    """
    deps = list(manifest_dependencies or ())
    labels: dict[tuple[str, str], str | None] = {}
    if lockfile is not None:
        for label, row in lockfile.marketplace_index().items():
            labels[label] = None if row is None else row.get_unique_key()
    entries = [(depth, repo_url or "", key) for key, depth, repo_url, _label in resolved]
    for key, _depth, _repo_url, label in resolved:
        if label is not None:
            labels[label] = key
    order: dict[str, int] = {}
    for index, dep_ref in enumerate(deps):
        key = dep_ref.get_unique_key()
        if getattr(dep_ref, "is_marketplace", False):
            pair = (dep_ref.marketplace_name, dep_ref.marketplace_plugin_name)
            key = labels.get(pair) or key
        order.setdefault(key, index)
    if lockfile is not None and not entries:
        # Without a resolved graph (replay, uninstall) the lock is the current graph; with
        # one, a prior lock's depths never reorder it, so fresh and upgraded installs agree.
        entries = [
            (row.depth, row.repo_url or "", key)
            for key, row in lockfile.dependencies.items()
            if key != "."
        ]
    for offset, (_depth, _repo_url, key) in enumerate(sorted(entries)):
        order.setdefault(key, len(deps) + offset)
    return order


def project_declaration_order(project_root, lockfile=None) -> dict[str, int]:
    """:func:`declaration_order` of the ``apm.yml`` at *project_root*; empty when unreadable.

    *lockfile* is the lock the caller decides on (a re-anchored or post-uninstall lock);
    without one, the lock beside the manifest.
    """
    if project_root is None:
        return {}
    try:
        from apm_cli.core.scope import manifest_file
        from apm_cli.models.apm_package import APMPackage

        package = APMPackage.from_apm_yml(manifest_file(Path(project_root)))
    except Exception:
        return {}
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    if lockfile is None:
        try:
            lockfile = LockFile.read(get_lockfile_path(Path(project_root)))
        except Exception:
            lockfile = None
    return declaration_order(package.get_all_apm_dependencies(), lockfile)


def node_id(dependency_ref) -> str:
    """The resolver's node id for *dependency_ref* (``DependencyNode.get_id``)."""
    key = dependency_ref.get_unique_key()
    return f"{key}#{dependency_ref.reference}" if dependency_ref.reference else key


def select_skill_winners(claims: Iterable[SkillClaim]) -> SkillWinners:
    """Pick, once, which packages may deploy each skill name more than one package claims.

    Every claim deeper than a name's shallowest claim loses it. Among claims
    tied at that depth the first declared (lowest ``order``, then node id) wins
    the shared paths (``SKILL.md`` and every file both ship); the others still
    deploy their unique members (#3288 member ownership, #6300). A package that
    claims the same name twice (two routes to one folder) does not collide with
    itself.
    """
    ordered = sorted(claims, key=lambda claim: (claim.depth, claim.order, claim.node_id))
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
            winners[name] = top[0]
        if not deeper:
            continue
        shadowed[name] = deeper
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


def _graph_entries(dependency_graph) -> list[tuple[str, int, str, tuple[str, str] | None]]:
    """``(key, depth, repo_url, marketplace label)`` of every package the resolved graph holds."""
    tree = getattr(dependency_graph, "dependency_tree", None)
    entries = []
    for node in getattr(tree, "nodes", {}).values() if tree is not None else ():
        ref = node.dependency_ref
        if node.depth < 1:
            continue
        market = getattr(ref, "marketplace_name", None)
        plugin = getattr(ref, "marketplace_plugin_name", None)
        label = (market, plugin) if market and plugin else None
        entries.append((ref.get_unique_key(), node.depth, ref.repo_url, label))
    return entries


def _retained_claims(lockfile, integrated: set[str], ranks, declared=None) -> list[SkillClaim]:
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
            order = (declared or {}).get(key, SkillClaim.order)
            claims.append(SkillClaim(key, depth, nid, frozenset(names), order))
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
    graph = getattr(ctx, "dependency_graph", None)
    ranks = _graph_ranks(graph)
    lockfile = getattr(ctx, "existing_lockfile", None)
    package = getattr(ctx, "apm_package", None)
    declared = declaration_order(
        package.get_all_apm_dependencies() if package else (), lockfile, _graph_entries(graph)
    )
    skill_pairings = skill_pairings or {}
    skill_subsets = skill_subsets or {}
    skill_integrator = ctx.integrators["skill"]
    skill_integrator.skill_source_memo = {}
    claims: list[SkillClaim] = []
    listings: dict[str, tuple[object, object]] = {}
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
        listing = decided_skill_sources(skill_integrator, info, skill_subsets.get(key))
        listings[key] = (info, listing)
        names = effective_skill_names(
            info,
            selected=selected,
            skill_pairing=skill_pairings.get(key),
            target_names=target_names,
            source_selection=listing,
        )
        claims.append(SkillClaim(key, depth, nid, names, declared.get(key, SkillClaim.order)))
    claims += _retained_claims(lockfile, set(integrated), ranks, declared)
    winners = select_skill_winners(claims)
    from apm_cli.install.service import InstallService

    frozen = InstallService.frozen_disposition(ctx).replay
    if frozen:
        winners = honor_recorded_winners(winners, lockfile)
    skill_integrator.skill_winners = winners
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    # Who owns each member before this run's writes: the lock's active owners.
    skill_integrator.skill_member_owners = (
        dict(DeploymentLedgerCodec.active_file_owners(lockfile)) if lockfile is not None else {}
    )
    skill_integrator.skill_winner_members = _winner_members(winners, listings)
    if frozen:
        return winners
    announce_winner_changes(
        winners,
        lockfile,
        getattr(ctx, "diagnostics", None),
        dry_run=bool(getattr(ctx, "dry_run", False)),
    )
    return winners


def _deploys_skill(value: str, name: str) -> bool:
    """Whether a lock path is the ``<name>`` folder beneath a ``skills`` root or its SKILL.md.

    A preserved asset inside the folder (``review/beta.md``) is no ownership of the skill.
    """
    parts = value.rstrip("/").split("/")
    return any(
        parts[i] == "skills" and parts[i + 1] == name and parts[i + 2 :] in ([], ["SKILL.md"])
        for i in range(len(parts) - 1)
    )


def _prior_owners(lockfile, name: str) -> list[str]:
    """Every package whose prior lock row deploys the skill *name*, wherever it ranks now."""
    return [
        key
        for key, row in (getattr(lockfile, "dependencies", None) or {}).items()
        if key != "." and any(_deploys_skill(value, name) for value in row.deployed_files or ())
    ]


def honor_recorded_winners(winners: SkillWinners, lockfile) -> SkillWinners:
    """Keep the owner the lock records for each tied skill (#6662 review).

    A frozen install or a replay cannot move a skill: the new precedence would shadow
    the recorded writer while ownership checks stop the new one, deploying neither.
    Only a writable install applies the precedence (and its one notice).
    """
    if lockfile is None or not winners.tied:
        return winners
    won, shadowed, tied = dict(winners.winners), dict(winners.shadowed), dict(winners.tied)
    changed = False
    for name, top in winners.tied.items():
        owners = [key for key in _prior_owners(lockfile, name) if key in top]
        if len(owners) != 1 or owners[0] == top[0]:
            continue
        owner, changed = owners[0], True
        tied[name] = (owner, *(key for key in top if key != owner))
        won[name] = owner
    if not changed:
        return winners
    return SkillWinners(winners=won, shadowed=shadowed, tied=tied)


def announce_winner_changes(winners: SkillWinners, lockfile, diagnostics, *, dry_run=False):
    """One line per equal-depth skill whose winner differs from the prior lock's (#6300).

    "Once" comes from the lock transition: the prior lock records the replaced
    owner, the new lock the winner, so a repeat install has nothing to say.
    """
    if diagnostics is None or lockfile is None:
        return
    for name in sorted(winners.tied):
        winner = winners.winners.get(name)
        prior = [key for key in _prior_owners(lockfile, name) if key != winner]
        if winner is None or len(prior) != 1:
            continue
        verb = "would deploy" if dry_run else "now deploys"
        diagnostics.warn(
            f"Skill '{name}' {verb} from '{winner}' (declared first at the same depth), "
            f"replacing '{prior[0]}'"
        )


def _skill_source(info, listing, name: str):
    """The source folder *listing* deploys as skill *name*, if any."""
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    root = getattr(listing, "native_root", None) or getattr(info, "install_path", None)
    if getattr(listing, "route", None) == "native" and root is not None:
        if promoted_skill_name(Path(root).name) == name:
            return Path(root)
    for source in (getattr(listing, "children", None) or {}).values():
        if promoted_skill_name(Path(source).name) == name:
            return Path(source)
    return None


def _winner_members(winners: SkillWinners, listings) -> dict[str, frozenset[str]]:
    """For each tied skill, the member paths (relative to the folder) its winner ships."""
    members: dict[str, frozenset[str]] = {}
    for name, top in winners.tied.items():
        info, listing = listings.get(top[0], (None, None))
        source = _skill_source(info, listing, name) if listing is not None else None
        if source is not None and source.is_dir():
            members[name] = frozenset(
                path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()
            )
    return members


def member_write_allowed(
    integrator, entry: str, owner: str, skill_name: str, folder: str = ""
) -> bool:
    """Whether *owner* may write the skill member *entry* (one lock value).

    A replay writes only what the lock records for *owner*. At equal depth a tie
    loser never writes a path the first-declared winner owns, written this run or
    recorded in the lock, so the winner keeps SKILL.md and every shared file while
    the loser's unique members still deploy (#3288, #6300).
    """
    replay = getattr(integrator, "_replay_owners", None)
    if replay is not None and replay.get(entry, owner) != owner:
        return False
    winners = getattr(integrator, "skill_winners", None) or NO_COLLISIONS
    if not winners.tie_loser(owner, skill_name):
        return True
    shipped = (getattr(integrator, "skill_winner_members", None) or {}).get(skill_name, ())
    if folder and entry.startswith(f"{folder}/") and entry[len(folder) + 1 :] in shipped:
        return False  # the winner ships this path, whichever package writes first
    owners = getattr(integrator, "skill_member_owners", None) or {}
    return owners.get(entry) != winners.winner_of(skill_name)


def note_member_owners(integrator, entries, owner: str) -> None:
    """Record that *owner* wrote each skill member *entry* in this run."""
    owners = getattr(integrator, "skill_member_owners", None)
    if owners is None:
        owners = integrator.skill_member_owners = {}
    owners.update(dict.fromkeys(entries, owner))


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
        if winners.tie_loser(key, name):
            continue  # a same-depth loss is announced once, when the winner changes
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
