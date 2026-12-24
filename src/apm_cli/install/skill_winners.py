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
from typing import Any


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
    # A stable sort on (depth, repo_url) only: ties keep the lock's (or graph's) order,
    # as LockFile.get_all_dependencies() does; the key never breaks a tie.
    ranked_entries = sorted(entries, key=lambda entry: (entry[0], entry[1]))
    for offset, (_depth, _repo_url, key) in enumerate(ranked_entries):
        order.setdefault(key, len(deps) + offset)
    return order


@dataclass(frozen=True)
class PrecedenceIndex:
    """The one same-name precedence for skills, agents, prompts and instructions (#5832,
    #6300, #6610, OpenAPM req-pr-003), for install, uninstall rebuild, re-anchor and
    replay alike.

    Packages rank by ``(depth, declared index, unique key)``, a total order: the
    shallowest first, then the first declared (:func:`declaration_order`), then the key.
    Built once per decision; ranking a key is O(1).
    """

    depths: Mapping[str, int] = field(default_factory=dict)
    declared: Mapping[str, int] = field(default_factory=dict)

    @staticmethod
    def key_of(depth: int, declared: int, tiebreak: str) -> tuple[int, int, str]:
        """The one precedence tuple: shallowest, then first declared, then *tiebreak*."""
        return (depth, declared, tiebreak)

    def rank(self, key: str) -> tuple[int, int, str]:
        return self.key_of(
            self.depths.get(key, UNRANKED_DEPTH), self.declared.get(key, UNRANKED_DEPTH), key
        )

    def depth(self, key: str) -> int:
        return self.depths.get(key, UNRANKED_DEPTH)

    def ranks(self, key: str) -> bool:
        """Whether *key* has a depth this index knows."""
        return key in self.depths

    def first(self, keys: Iterable[str]) -> str | None:
        """The key that wins among *keys*, or ``None`` when there is none."""
        return min(keys, key=self.rank, default=None)

    def ordered(self, keys: Iterable[str]) -> list[str]:
        return sorted(keys, key=self.rank)

    @classmethod
    def from_lock(cls, lockfile: Any, declared: Mapping[str, int]) -> PrecedenceIndex:
        """The lock as the current graph (uninstall, re-anchor, replay): its depths."""
        depths = {
            key: row.depth
            for key, row in (lockfile.dependencies.items() if lockfile is not None else ())
            if key != "." and isinstance(row.depth, int)
        }
        return cls(depths, dict(declared))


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
    ordered = sorted(
        claims, key=lambda claim: PrecedenceIndex.key_of(claim.depth, claim.order, claim.node_id)
    )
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
            parts = value.rstrip("/").split("/")
            # A skill folder or any member beneath one (a member-only provider still
            # claims it), under registered roots and legacy/dynamic .../skills/.
            for i in range(1, len(parts)):
                if "/".join(parts[:i]) in roots or parts[i - 1] == "skills":
                    names.add(parts[i])
                    break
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
    skill_integrator.skill_tie_withheld = set()  # this run's tie-withheld members only
    skill_integrator.skill_member_writers = member_writers(
        winners, listings, deployment_plans, lockfile, skill_pairings
    )
    skill_integrator.skill_tied_sources = tied_source_names(
        winners, listings, lockfile, getattr(ctx, "apm_modules_dir", None)
    )
    # The winner-change notice waits for the committed lock (announce_committed_winners).
    return winners


def _deployed_skill(value: str, prefixes) -> str | None:
    """The skill a lock path owns: its ``<name>`` folder beneath a ``skills`` root or its
    SKILL.md. A preserved asset inside the folder (``review/beta.md``) owns no skill.
    """
    folder = value.rstrip("/")
    if folder.endswith("/SKILL.md"):
        folder = folder[: -len("/SKILL.md")]
    parent, _, last = folder.rpartition("/")
    # A registered skill root (e.g. agent-data/workflows) or a legacy .../skills/ parent.
    if last and (parent in prefixes or parent.rsplit("/", 1)[-1] == "skills"):
        return last
    return None


def shadowed_skill_message(
    name: str, shallower: tuple[str, ...], losers: list[str]
) -> tuple[str, str]:
    """The one line for a skill name a shallower package wins, and its detail (#7075)."""
    kept = "', '".join(package_label(key) for key in shallower)
    losers = [package_label(loser) for loser in losers]
    skipped = ", ".join(f"'{loser}'" for loser in losers)
    message = (
        f"Skill '{name}': kept '{kept}' (declared at a shallower depth), "
        f"skipped {len(losers)}: {skipped}."
    )
    detail = "\n".join(
        f"'{loser}' also ships skill '{name}'; its copy is not deployed." for loser in losers
    )
    return message, detail


def package_label(key: str) -> str:
    """*key* in the one local-path form APM prints: in CI an absolute local package is
    never named by its parent folders (``core/json_envelope.local_path_field``)."""
    from apm_cli.core.json_envelope import local_path_field

    prefix = "local:" if key.startswith("local:") else ""
    return prefix + (local_path_field(key[len(prefix) :], mode="text") or key[len(prefix) :])


def skill_owner_index(lockfile) -> dict[str, list[str]]:
    """Skill name -> every package whose lock row deploys it, in lock order: one pass over
    the lock, shared by every tied name (never one scan per skill, #6693 review)."""
    from apm_cli.integration.targets import skills_root_prefixes

    prefixes = frozenset(skills_root_prefixes())
    index: dict[str, list[str]] = {}
    for key, row in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == ".":
            continue
        names = {_deployed_skill(value, prefixes) for value in row.deployed_files or ()}
        for name in sorted(names - {None}):
            index.setdefault(name, []).append(key)
    return index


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
    recorded = skill_owner_index(lockfile)
    for name, top in winners.tied.items():
        owners = [key for key in recorded.get(name, ()) if key in top]
        if len(owners) != 1 or owners[0] == top[0]:
            continue
        owner, changed = owners[0], True
        tied[name] = (owner, *(key for key in top if key != owner))
        won[name] = owner
    if not changed:
        return winners
    return SkillWinners(winners=won, shadowed=shadowed, tied=tied)


def announce_winner_changes(
    winners: SkillWinners, lockfile, diagnostics, *, dry_run=False, committed=None
):
    """One line per equal-depth skill whose winner differs from the prior lock's (#6300).

    "Once" comes from the lock transition: the prior lock records the replaced
    owner, the new lock the winner, so a repeat install has nothing to say. With a
    *committed* lock the winner is the owner it records, so a kept user edit or a
    failed write announces nothing.
    """
    if diagnostics is None or lockfile is None or not winners.tied:
        return
    before = skill_owner_index(lockfile)
    after = skill_owner_index(committed) if committed is not None else None
    for name in sorted(winners.tied):
        winner = winners.winners.get(name)
        if after is not None:
            now = after.get(name, [])
            winner = now[0] if len(now) == 1 else None
        prior = [key for key in before.get(name, ()) if key != winner]
        if winner is None or len(prior) != 1:
            continue
        verb = "would deploy" if dry_run else "now deploys"
        diagnostics.warn(
            f"Skill '{name}' {verb} from '{package_label(winner)}' (declared first at the "
            f"same depth), replacing '{package_label(prior[0])}'"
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


def _source_members(info, listing, plan, name: str) -> frozenset[str] | None:
    """The member paths (relative to the folder) the copy deploys for skill *name*."""
    import os

    from apm_cli.integration.skill_support import _build_deployable_copy_ignore

    source = _skill_source(info, listing, name) if listing is not None else None
    if source is None or not source.is_dir():
        return None
    native = getattr(listing, "route", None) == "native"
    ignore = _build_deployable_copy_ignore(
        source_plan=getattr(plan, "source_plan", None), exclude_apm=native
    )
    members = set()
    for directory, dirs, files in os.walk(source):
        skipped = set(ignore(directory, [*dirs, *files]))
        dirs[:] = [entry for entry in dirs if entry not in skipped]
        base = Path(directory).relative_to(source)
        members.update((base / entry).as_posix() for entry in files if entry not in skipped)
    return frozenset(members)


@dataclass(frozen=True)
class MemberWriters:
    """One tied skill's member decision: providers in rank order, each with what it ships."""

    # (key, member paths relative to the skill folder, skill roots it deploys to)
    providers: tuple[tuple[str, frozenset[str], frozenset[str]], ...] = ()
    listed: frozenset[str] = frozenset()  # providers whose current sources were read
    # (member, root) -> the first provider in rank that ships it, built once (#6693 review).
    _first: dict[tuple[str, str], str] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    def __post_init__(self) -> None:
        first = self._first
        for key, members, roots in self.providers:
            for member in members:
                for root in roots:
                    first.setdefault((member, root), key)

    def writer(self, member: str, root: str) -> str | None:
        """The first provider in rank that ships *member* into skill root *root*: O(1)."""
        return self._first.get((member, root))


def _recorded_members(lockfile, key: str) -> dict[str, tuple[frozenset, frozenset]]:
    """Skill name -> ``(members, roots)`` the lock records for *key* (a package not read
    now): one pass over its row, shared by every tied name (#6693 review)."""
    from apm_cli.integration.targets import skills_root_prefixes

    row = lockfile.get_dependency(key) if lockfile is not None else None
    if row is None:
        return {}
    prefixes = skills_root_prefixes()
    found: dict[str, tuple[set, set]] = {}
    for value in row.deployed_files or ():
        parts = value.rstrip("/").split("/")
        for i in range(1, len(parts) - 1):
            root = "/".join(parts[:i])
            if root in prefixes or parts[i - 1] == "skills":
                members, roots = found.setdefault(parts[i], (set(), set()))
                members.add("/".join(parts[i + 1 :]))
                roots.add(root)
    return {name: (frozenset(m), frozenset(r)) for name, (m, r) in found.items()}


def _skill_root_entry(target, name: str) -> str:
    """The lock-entry root of *target*'s skill folders (``cowork://skills`` for external roots).

    Derived through the target's own locator codec, so it matches deployed entries.
    """
    encoder = getattr(target, "external_locator_encoder", None)
    if encoder is None:
        return target.skills_rel_root
    base = Path("/apm-skill-root")
    return encoder(base / name, base).rpartition("/")[0]


def _plan_roots(plan, name: str, pairing=None) -> frozenset[str]:
    """The skill roots (``.claude/skills``) a *plan* writes skill *name* into.

    A target pairing narrows each root as the copy does (a root shared by several
    targets takes the union of their paired skills).
    """
    from apm_cli.integration.skill_integrator import SkillIntegrator

    by_root: dict[str, list[str]] = {}
    for target in getattr(plan, "projection_targets", None) or ():
        if target.supports("skills"):
            by_root.setdefault(_skill_root_entry(target, name), []).append(target.name)
    roots = set()
    for root, names in by_root.items():
        allowed = SkillIntegrator._paired_name_filter(None, pairing, tuple(names))
        if allowed is None or name in allowed:
            roots.add(root)
    return frozenset(roots)


def member_writers(winners: SkillWinners, listings, plans=None, lockfile=None, pairings=None):
    """Each tied skill's :class:`MemberWriters` (ruling A rank, one writer per member).

    Install uses it, and re-anchor predicts the same writer. A tied provider this
    run does not read keeps its place with the members and roots the lock records.
    """
    decided = {}
    recorded_by_key: dict[str, dict] = {}
    for name, top in winners.tied.items():
        providers, listed = [], set()
        for key in top:
            info, listing = listings.get(key, (None, None))
            plan = (plans or {}).get(key)
            members = _source_members(info, listing, plan, name)
            if members is not None:
                pairing = (pairings or {}).get(key)
                roots = _plan_roots(plan, name, pairing) if plan is not None else skills_roots()
                providers.append((key, members, roots))
                listed.add(key)
            else:
                if key not in recorded_by_key:
                    recorded_by_key[key] = _recorded_members(lockfile, key)
                if (recorded := recorded_by_key[key].get(name)) is not None:
                    providers.append((key, *recorded))
        decided[name] = MemberWriters(tuple(providers), frozenset(listed))
    return decided


def skills_roots() -> frozenset[str]:
    from apm_cli.integration.targets import skills_root_prefixes

    return skills_root_prefixes()


def member_write_allowed(
    integrator, entry: str, owner: str, skill_name: str, folder: str = "", copy=None
) -> bool:
    """Whether *owner* may write the skill member *entry* (one lock value).

    A replay writes only what the lock records for *owner*. At equal depth each
    member has one writer, the first tied provider (ruling A rank) that ships it
    (:func:`member_writers`), so the first declared keeps SKILL.md and every file
    it ships while the others' unique members still deploy (#3288, #6300). A frozen
    user-scope install keeps a member an earlier link spelling wrote (#7410); *copy*
    is the ``(source, destination)`` folder pair.
    """
    if copy is not None and entry.endswith(".md") and entry.startswith(f"{folder}/"):
        from apm_cli.integration.skill_adoption import keeps_earlier_link_spelling

        if keeps_earlier_link_spelling(integrator, *copy, entry[len(folder) + 1 :]):
            return False
    replay = getattr(integrator, "_replay_owners", None)
    if replay is not None and entry in replay:
        # A replay (frozen, audit) restores what the lock records: its per-file owner
        # decides, and the member ranking applies only to unrecorded paths.
        return replay[entry] == owner
    winners = getattr(integrator, "skill_winners", None) or NO_COLLISIONS
    tied = winners.tied.get(skill_name, ())
    if owner not in tied:
        return True
    decision = (getattr(integrator, "skill_member_writers", None) or {}).get(skill_name)
    member = entry[len(folder) + 1 :] if folder and entry.startswith(f"{folder}/") else None
    if decision is not None and member is not None:
        writer = decision.writer(member, folder.rpartition("/")[0])
        if writer is not None and writer != owner:
            # Another tied provider writes it: never a member this package keeps.
            withheld = getattr(integrator, "skill_tie_withheld", None)
            if withheld is None:
                withheld = integrator.skill_tie_withheld = set()
            withheld.add(entry)  # one set, grown in place
        if writer is not None:
            return writer == owner  # one writer per member and root, whatever the order
    # Only a provider whose current sources were not read keeps its recorded member.
    listed = decision.listed if decision is not None else frozenset()
    recorded = (getattr(integrator, "skill_member_owners", None) or {}).get(entry)
    return recorded is None or recorded == owner or recorded not in tied or recorded in listed


def keeps_skipped_member(integrator, path) -> bool:
    """Whether a member the copy left unwritten stays its package's (kept, never stale).

    Not when another tied provider writes it (:func:`member_write_allowed`): that
    member belongs to its writer, so keeping it would re-claim the writer's file.
    """
    if getattr(integrator, "_materialization_session", None) is None:
        return False
    if not getattr(integrator, "_skill_targets", None):
        return False
    session = integrator._materialization_session
    withheld = getattr(integrator, "skill_tie_withheld", ())
    # The same locator codec as the withheld entries (cowork://skills/... for external
    # roots): one O(1) set lookup per member, never a scan of the withheld set (#6693).
    return integrator._skill_path_entry(Path(path), session.root) not in withheld


def kept_folder(integrator, source: Path, destination: Path, ignore, owned) -> None:
    """A folder kept as the user's keeps each lock-recorded member its package ships (#7697)."""
    from apm_cli.integration.skill_adoption import _rendered_members

    integrator._skill_can_complete = False
    sess, walk = integrator._materialization_session, integrator.walk_source_tree
    for member in _rendered_members(source, destination, walk_source=walk, ignore=ignore):
        if sess and member.is_file() and integrator._skill_path_entry(member, sess.root) in owned:
            integrator._skill_member_skipped(member)


def note_member_owners(integrator, entries, owner: str) -> None:
    """Record that *owner* wrote each skill member *entry* in this run."""
    owners = getattr(integrator, "skill_member_owners", None)
    if owners is None:
        owners = integrator.skill_member_owners = {}
    owners.update(dict.fromkeys(entries, owner))


def announce_committed_winners(ctx, committed) -> None:
    """After the lock commits, name each equal-depth skill whose recorded owner changed."""
    integrators = getattr(ctx, "integrators", None)
    skill = integrators.get("skill") if isinstance(integrators, dict) else None
    winners = getattr(skill, "skill_winners", None)
    if winners is not None and winners.tied:
        prior, diagnostics = getattr(ctx, "existing_lockfile", None), ctx.diagnostics
        announce_winner_changes(winners, prior, diagnostics, committed=committed)
        sources = getattr(skill, "skill_tied_sources", None) or {}
        announce_renamed_ties(winners, sources, prior, committed, diagnostics)


def announce_renamed_ties(winners: SkillWinners, sources, prior, committed, diagnostics) -> None:
    """One warning per tie of skills whose source names differ but deploy under one
    folder name (``Review`` and ``review``, #7083): one folder cannot hold both.

    A tie of the same source name stays silent (#6300). "Once" comes from the lock
    transition: the warning is printed only when a tied package is new to the lock or
    changed since it, so a repeat install has nothing to say.
    """
    if diagnostics is None:
        return
    for name in sorted(winners.tied):
        named = sources.get(name) or {}
        keys = [key for key in winners.tied[name] if key in named]
        if len(keys) < 2 or len({named[key] for key in keys}) < 2:
            continue
        if not any(_row_changed(prior, committed, key) for key in keys):
            continue
        from apm_cli.utils.diagnostics import shown_name

        # Folder names come from package content: one escaped line each (no forged [!]).
        listed = " and ".join(
            f"'{shown_name(named[key])}' (from '{package_label(key)}')" for key in keys
        )
        diagnostics.warn(
            f"Skills {listed} both deploy as skill '{name}', so one folder cannot hold "
            "both. Rename one skill to keep both."
        )


def tied_source_names(winners: SkillWinners, listings, lockfile, apm_modules_dir):
    """Each tied skill name's source folder name per package (``Review`` for ``review``).

    A package this run lists is read from its listing; one the lock retains (a
    targeted install of another package) from its installed tree, so the install
    that creates a tie names it whichever package it installs (#7083).
    """
    sources: dict[str, dict[str, str]] = {}
    for name, keys in winners.tied.items():
        named = sources[name] = {}
        for key in keys:
            if key in listings:
                source = _skill_source(*listings[key], name)
                found = source.name if source is not None else None
            else:
                found = _retained_source_name(lockfile, apm_modules_dir, key, name)
            if found is not None:
                named[key] = found
    return sources


def _retained_source_name(lockfile, apm_modules_dir, key: str, name: str) -> str | None:
    """The folder a lock-retained package ships as skill *name*: its native root or a
    child of ``.apm/skills/`` or ``skills/`` (``None`` when it cannot be read)."""
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    row = lockfile.get_dependency(key) if lockfile is not None else None
    if row is None or apm_modules_dir is None:
        return None
    try:
        root = row.to_dependency_ref().get_install_path(Path(apm_modules_dir))
        if (root / "SKILL.md").is_file() and promoted_skill_name(root.name) == name:
            return root.name
        for container in (root / ".apm" / "skills", root / "skills"):
            for child in sorted(container.iterdir()) if container.is_dir() else ():
                if promoted_skill_name(child.name) == name and (child / "SKILL.md").is_file():
                    return child.name
    except (OSError, ValueError):
        return None
    return None


def _row_changed(prior, committed, key: str) -> bool:
    """Whether *key*'s package is new to the lock or resolved differently since *prior*."""
    before = prior.get_dependency(key) if prior is not None else None
    after = committed.get_dependency(key) if committed is not None else None
    if before is None or after is None:
        return True
    return (before.resolved_commit, before.content_hash) != (
        after.resolved_commit,
        after.content_hash,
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
        if winners.tie_loser(key, name):
            continue  # a same-depth loss is announced once, when the winner changes
        if diagnostics is not None:
            shallower = winners.shallower_of(name)
            diagnostics.same_name_grouped(
                f"shadowed-skill:{name}",
                key,
                lambda losers, name=name, shallower=shallower: shadowed_skill_message(
                    name, shallower, losers
                ),
            )
    if native_lost:
        # Only the root is contested: its uncontested children still deploy.
        return SkillSourceSelection("subskills" if kept else "none", None, kept)
    return SkillSourceSelection(selection.route, selection.native_root, kept)


def ranked(prepared, config, lockfile=None, render_root=None):
    """Audit replay's prepared packages in install's order, claiming as install does.

    Same-name agents, prompts and instructions go to the shallowest, then first
    declared, package (#6610); a path *lockfile* records keeps its recorded owner,
    rendered under *render_root*, so the replay renders what install deployed. An
    attribution replay (``config.on_package``) needs every package's own output,
    so it ranks nothing and claims nothing, as :func:`replay_skill_winners` does.
    """
    from apm_cli.core.scope import manifest_root
    from apm_cli.integration.same_name_winners import replay_in_rank

    if config.on_package is not None:
        return iter(prepared)

    root = manifest_root(config.project_root, user_scope=config.user_scope)
    declared = project_declaration_order(root)
    return replay_in_rank(prepared, declared, lockfile=lockfile, render_root=render_root)
