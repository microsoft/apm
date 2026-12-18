"""Commit-based admission of immutable edges before single-version hoisting."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from apm_cli.core.remediation import (
    FROZEN_LOCKFILE_STALE,
    IMMUTABLE_REQUIREMENTS_CONFLICT,
    IMMUTABLE_REQUIREMENTS_CONFLICT_FROZEN,
    VERSION_RANGES_CONFLICT,
    VERSION_RANGES_CONFLICT_FROZEN,
)
from apm_cli.marketplace.semver import SemVer, parse_semver, prerelease_allowed, satisfies_range
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.types import (
    GitReferenceType,
    RemoteRef,
    ResolvedReference,
    parse_git_reference,
)
from apm_cli.utils.credential_rendering import display_ref

from .dependency_graph import DependencyNode
from .lockfile import LockFile
from .revision_pins import is_full_revision_pin


class ReferenceResolver(Protocol):
    """Existing downloader operations needed to prove ref equivalence."""

    def list_remote_refs(self, dep_ref: DependencyReference) -> Iterable[RemoteRef]: ...

    def resolve_git_reference(self, repo_ref: DependencyReference) -> ResolvedReference: ...


class ImmutableRequirementError(ValueError):
    """An immutable requirement cannot be satisfied or verified."""


def _frozen_stale(detail: str) -> ImmutableRequirementError:
    """The one --frozen stale-lock refusal of this owner, with its remedy."""
    return ImmutableRequirementError(f"--frozen: {detail} {FROZEN_LOCKFILE_STALE.sentence()}")


def _ranges_conflict(key: str, chains: str, detail: str, *, from_lock: bool = False):
    """The one conflicting-version-ranges refusal (req-rs-001 clause 2) and its remedy."""
    advice = VERSION_RANGES_CONFLICT_FROZEN if from_lock else VERSION_RANGES_CONFLICT
    return ImmutableRequirementError(
        f"Cannot resolve {key}: conflicting version ranges.{chains}\n"
        f"{detail} APM does not substitute one requirement for another.\n"
        f"{advice.sentence()}"
    )


class RangeRepick(ImmutableRequirementError):
    """A range found after selection excludes *key*'s release: select it again (F1')."""

    def __init__(self, key: str, pick: RangePick, seen: list) -> None:
        super().__init__(f"{key} is selected again at {pick.tag}")
        self.key = key
        self.pick = pick
        self.seen = seen


@dataclass(frozen=True)
class RangePick:
    """A version-range diamond's selection (req-rs-001 clause 1, #6797).

    *version* is the highest release every reachable range admits; *constraint* and
    *parent* are the forcing chain's: the range that bounds it from above (ties, or
    no bound at the newest release: the shallowest, then first).
    """

    version: str
    tag: str
    constraint: str
    parent: DependencyReference | None
    replayed: bool = False
    sha: str = ""  # the tag's commit: materialization fetches it, never another tag


@dataclass(frozen=True)
class _Requirement:
    dependency: DependencyReference
    chain: str
    parent: DependencyReference | None = None
    depth: int = 0


def _replays_locked_proxy_archive(dep: DependencyReference, locked) -> bool:
    """Return True when a commit-less lock row is a proxy archive this run replays.

    A registry proxy serves an archive, not a Git commit, so its lock row pins
    the proxy route, the requested ref and the archive content hash. The row
    stays verifiable when the current routing lands on that same proxy and the
    ref is unchanged; materialization then checks the locked content hash (#4172).
    """
    from .artifactory_orchestrator import ArtifactoryRouter

    return (
        bool(locked.content_hash)
        and locked.resolved_ref == dep.reference
        and ArtifactoryRouter.routes_to_locked_proxy(dep, locked)
    )


def _locked_ref_matches(dep: Any, locked: Any) -> bool:
    """Whether a requirement names exactly the locked ref (raw compare, never printed)."""
    return dep.reference == locked.resolved_ref


def _drop_pick(dep: DependencyReference) -> None:
    """Forget a pass's diamond pick; the next pass reapplies any pick it forces."""
    dep.range_pick = dep.range_tag = dep.range_sha = None
    dep.range_constraint = dep.range_parent = None
    # A same-repository child pins its parent's commit for the pass that chose it
    # (same_repo_pin); a later pass must not fetch that release (Copilot :118).
    dep.fetch_commit = None


class ImmutableRequirements:
    """Preserve immutable obligations independently of materialization winners.

    Ordinary, repeated requirements need no remote calls. Distinct literal
    refs are compared by commit, with one remote listing per repository.
    Branches keep their existing resolution policy. Ranges are recorded and
    the selected release must satisfy every one of them (req-rs-001): the
    lock's release under ``--frozen``, else the resolver's selection through
    :meth:`require_ranges`. Nothing picks a release that satisfies them all.
    """

    def __init__(
        self,
        root_name: str,
        resolver: ReferenceResolver | None = None,
        lockfile: LockFile | None = None,
        *,
        frozen: bool = False,
        update_refs: bool = False,
        update_scope: Callable[[DependencyReference], bool] | None = None,
        forced: Mapping[str, RangePick] | None = None,
        carried: Mapping[str, list] | None = None,
        releases: dict | None = None,
    ) -> None:
        self._root_name = root_name
        # Re-selection (#6797, F1'): picks earlier passes proved, and every range they saw.
        self._forced = dict(forced or {})
        self._carried = {key: list(seen) for key, seen in (carried or {}).items()}
        # One decision per diamond, from the ranges known at its shallowest reach (#6797).
        self._picks: dict[str, RangePick | ImmutableRequirementError | None] = {}
        # Nodes admitted through a range edge (by identity: a download renames them),
        # and each edge's declared range: a download rewrites it to a tag in place.
        self._range_nodes: set[int] = set()
        self._declared: list[tuple[DependencyReference, str]] = []
        # Range edges in admission order: the BFS queue order a conflict is found in.
        self._order: list[tuple[str, _Requirement]] = []
        # One tag listing per package per install, shared by every pass (#6797).
        # Per package: (version, tag, sha, primary pattern?), listed once per install.
        self._releases: dict[str, list[tuple]] = {} if releases is None else releases
        # Pinned packages: the refs that record the pick, and whether the row is root.
        self._pinned: dict[str, tuple[tuple, bool]] = {}
        self._resolver = resolver
        self._lockfile = lockfile
        self._frozen = frozen
        self._update_refs = update_refs
        # The resolver's update scope: a targeted update re-resolves only the selected
        # subtree (#3649, #6271); without one, update_refs reaches every identity.
        self._update_scope = update_scope
        self._first: dict[str, _Requirement] = {}
        # Literal tag/commit requirements per package, each with its queue position.
        self._literals: dict[str, list[tuple[int, _Requirement]]] = {}
        # One queue position per range or literal edge (the FIFO schedule's cutoff).
        self._seq: dict[int, int] = {}
        self._conflicts: list[tuple[int, ImmutableRequirementError]] = []
        self._commits: dict[str, str | None] = {}
        self._remote_refs: dict[str, dict[tuple[str, GitReferenceType], list[RemoteRef]]] = {}
        self._ranges: dict[str, list[_Requirement]] = {}
        # Nodes by the id they had when admitted: the ids winner selection
        # records. A download later rewrites a range to its tag, changing the id.
        self._admitted: dict[str, DependencyNode] = {}

    def add(self, node: DependencyNode) -> None:
        """Validate one declared edge before its ref or materialization changes."""
        dep = node.dependency_ref
        self._admitted.setdefault(node.get_id(), node)
        if dep.pinned_by_parent and self._frozen:
            self._check_inherited_commit(dep, node)
        if (
            dep.is_local
            or dep.source in ("registry", "oci")  # oci: the digest is the immutable pin
            or dep.artifactory_prefix
            or not dep.reference
            # A commit inherited from the parent follows the parent's own requirement.
            or dep.pinned_by_parent
        ):
            return
        parent = node.parent.dependency_ref if node.parent is not None else None
        requirement = _Requirement(replace(dep), self._chain(node), parent, node.depth)
        key = dep.get_unique_key()
        if dep.ref_kind == "semver":
            self._range_nodes.add(id(node))
            self._declared.append((dep, dep.reference))
            self._order.append((key, requirement))
            self._seq[id(requirement)] = len(self._seq)
            self._ranges.setdefault(key, []).append(requirement)
            if self._frozen:
                self._check_locked_range(key)
            return
        self._seq[id(requirement)] = len(self._seq)
        self._literals.setdefault(key, []).append((self._seq[id(requirement)], requirement))
        first = self._first.setdefault(key, requirement)
        if first.dependency.reference != dep.reference:
            try:
                first_commit = self._commit(first, requirement.chain)
                commit = self._commit(requirement, first.chain)
            except ImmutableRequirementError as failure:
                if self._frozen:
                    raise
                # A verification failure waits for this edge's queue position too: an
                # excluding edge seen first discards it unseen (Copilot :206).
                self._conflicts.append((self._seq[id(requirement)], failure))
                return
            if first_commit is not None and commit is not None:
                try:
                    self._require_equal(first.chain, first_commit, requirement.chain, commit, key)
                except ImmutableRequirementError as conflict:
                    if self._frozen:
                        raise  # --frozen re-selects nothing: no edge is discarded unseen
                    # Raised when the queue reaches this edge (require_ranges): an
                    # excluding edge seen first discards it unseen (F1' FIFO, #6797).
                    self._conflicts.append((self._seq[id(requirement)], conflict))
            elif first_commit is None and commit is not None:
                self._first[key] = requirement
        if self._frozen:
            self._check_locked(requirement)

    def _check_inherited_commit(self, dep: DependencyReference, node: DependencyNode) -> None:
        """--frozen: a child fetched at its parent's commit must be locked at that commit.

        Proposed OpenAPM 0.1.93 req-mf-016 clause (e)(2) (#2818): a same-repository
        child comes from its declarer's snapshot, so a lock row recording another
        commit for it is the immutable-requirement conflict, naming both commits.
        """
        if not is_full_revision_pin(dep.reference) or self._lockfile is None:
            return
        locked = self._lockfile.get_dependency(dep.get_unique_key())
        recorded = getattr(locked, "resolved_commit", None)
        if not is_full_revision_pin(recorded):
            return
        key = dep.get_unique_key()
        locked_chain = f"apm.lock.yaml -> {key}@{display_ref(locked.resolved_ref) or 'HEAD'}"
        self._require_equal(
            locked_chain,
            recorded.strip().lower(),
            self._chain(node),
            dep.reference.strip().lower(),
            key,
        )

    def _chain(self, node: DependencyNode) -> str:
        parts = []
        current: DependencyNode | None = node
        while current is not None:
            edge = current.dependency_ref
            parts.append(f"{edge.get_unique_key()}@{display_ref(edge.reference) or 'HEAD'}")
            current = current.parent
        return " -> ".join([self._root_name, *reversed(parts)])

    def require_ranges(self, winner_ids: Mapping[str, str]) -> None:
        """Fail closed unless each selected release satisfies every recorded range.

        *winner_ids* maps each package to its selected node's id, recorded
        before or after a download rewrote a range to its tag. The node's live
        reference is read, so that tag is what is checked. A selection whose
        release cannot be read (a branch, a commit, an unresolved range) is
        left to the existing policy.
        """
        # A winner id is the node's add-time id or, once selection reran after
        # its download, its live id; look both up.
        nodes = {node.get_id(): node for node in self._admitted.values()}
        nodes.update(self._admitted)
        selections = {}
        for key in self._ranges:
            node, selected = self._winning_release(nodes.get(winner_ids.get(key, "")), key)
            if selected is not None:
                selections[key] = (node, selected)
        # The first edge in queue order, a range or a literal, that excludes its package's
        # selection decides (the pinned FIFO schedule): edges after it are not seen yet.
        edges = [(self._seq[id(r)], key, r) for key, r in self._order]
        edges += [(at, key, r) for key, listed in self._literals.items() for at, r in listed]
        conflicts = dict(self._conflicts)
        for at, key, requirement in sorted(edges, key=lambda edge: edge[0]):
            if at in conflicts:
                raise conflicts[at]
            node, selected = selections.get(key, (None, None))
            if selected is None or self._edge_admits(key, requirement, selected, node):
                continue
            if self._frozen or id(node) not in self._range_nodes:
                if requirement.dependency.ref_kind != "semver":
                    continue  # two literals: the immutable-requirement check decides
                # A literal pin is never re-selected (immutable); --frozen keeps the lock.
                self._require_satisfied(key, *selected, from_lock=False)
            self._reselect(key, selected[0], at)
        for key, (node, selected) in selections.items():
            # A range an earlier pass carried still holds the selection.
            if not self._satisfies_all(key, selected[0]):
                if self._frozen or id(node) not in self._range_nodes:
                    self._require_satisfied(key, *selected, from_lock=False)
                self._reselect(key, selected[0], len(self._seq))
        self._require_carried_literals()
        self._validate_final(nodes, winner_ids)

    def _validate_final(self, nodes: dict, winner_ids: Mapping[str, str]) -> None:
        """Class A guard (#6797): every finally-selected identity satisfies every range
        and literal it carries from earlier passes, whatever edge kind reaches it now.
        An unestablished version or commit never counts as compatible."""
        for key, carried in self._carried.items():
            node = nodes.get(winner_ids.get(key, ""))
            if node is None or not carried:
                continue
            node, selected = self._winning_release(node, key)
            dep = node.dependency_ref
            current = self._first.get(key) or next(iter(self._ranges.get(key, [])), None)
            chain = current.chain if current is not None else key
            commit = (
                self._release_sha(key, selected[1], dep)
                if selected is not None
                else (self._commit(current) if current is not None else None)
            )
            if selected is None and commit is not None:
                listed = self._release_list(key, dep)
                selected = next(((v, t) for v, t, sha, _p in listed if sha == commit), None)
            ranges = [r for r in carried if r.dependency.ref_kind == "semver"]
            if ranges and (selected is None or not all(_admits(r, selected[0]) for r in ranges)):
                tag = selected[1] if selected is not None else "an unestablished release"
                every = "".join(f"\n  {r.chain}" for r in [*ranges, *self._ranges.get(key, [])])
                missed = ", ".join(dict.fromkeys(r.dependency.reference for r in ranges))
                raise _ranges_conflict(
                    key, every, f"Selected {tag}, which does not satisfy {missed}."
                )
            for literal in (r for r in carried if r.dependency.ref_kind != "semver"):
                other = self._commit(literal, chain)
                if other is not None and commit != other:
                    self._require_equal(literal.chain, other, chain, commit or "unknown", key)

    def _require_carried_literals(self) -> None:
        """A literal seen in an earlier pass stays considered (0.1.101): this pass's
        literal on the same identity must name the same commit, or the install fails
        closed naming both pins (Copilot :194)."""
        for key, carried in self._carried.items():
            current = self._first.get(key)
            if current is None:
                continue
            commit = self._commit(current)
            for literal in (r for r in carried if r.dependency.ref_kind != "semver"):
                other = self._commit(literal, current.chain)
                if commit is not None and other is not None:
                    self._require_equal(literal.chain, other, current.chain, commit, key)

    def _edge_admits(self, key: str, requirement: _Requirement, selected: tuple, node) -> bool:
        if requirement.dependency.ref_kind == "semver":
            return _admits(requirement, selected[0])
        held = node.dependency_ref if node is not None else requirement.dependency
        sha = self._release_sha(key, selected[1], held)
        # An unestablished commit never counts as compatible (fail closed, clause 2).
        return sha is not None and self._literal_admits(requirement, sha)

    def _release_sha(self, key: str, tag: str, dep: DependencyReference) -> str | None:
        """The commit a selected release tag names: the pick's own (a replayed pick's is
        the lock's resolved_commit), the commit this install materialized for *dep*, this
        install's one listing, else the tag resolved. A remote lookup never replaces the
        fetched commit: a tag moved since cannot vouch for it (Copilot :347)."""
        for pick in (self._forced.get(key), self._picks.get(key)):
            if isinstance(pick, RangePick) and pick.tag == tag and pick.sha:
                return pick.sha
        fetched = getattr(dep, "resolved_reference", None)
        held = getattr(fetched, "resolved_commit", None)
        if tag in (getattr(fetched, "ref_name", None), getattr(fetched, "original_ref", None)):
            if isinstance(held, str) and is_full_revision_pin(held):
                return held.lower()
        listed = next((sha for _v, t, sha, _p in self._releases.get(key, []) if t == tag), None)
        if listed is not None or self._resolver is None:
            return listed
        try:
            return self._resolve_commit(replace(dep, reference=tag))
        except (OSError, RuntimeError, ValueError):
            return None

    def _satisfies_all(self, key: str, version: SemVer) -> bool:
        return all(_admits(r, version) for r in self._seen(key))

    def _seen(self, key: str) -> list[_Requirement]:
        """Every range seen for *key* in this install: this pass's and earlier passes'."""
        current = self._ranges.get(key, [])
        upto = getattr(self, "_seen_upto", None)
        if upto is not None:
            # Only edges queued up to the conflict are seen (FIFO schedule).
            current = [r for r in current if self._seq.get(id(r), -1) <= upto]
        carried = [
            r
            for r in self._carried.get(key, [])
            if r.dependency.ref_kind == "semver" and r not in current
        ]
        return [*carried, *current]

    def _reselect(self, key: str, selected: SemVer, upto: int) -> None:
        """Select *key* again against every range seen so far (F1', #6797).

        Each re-selection only lowers the release, so the passes terminate; no other
        package is searched. An empty set fails closed naming every range (clause 2).
        """
        self._seen_upto = upto
        seen = self._seen(key)
        self._picks.pop(key, None)
        pick = self._decide(key, seen, allow_single=True)
        if pick is None:
            raise ImmutableRequirementError(f"Cannot resolve {key}: no release tags to select.")
        version = parse_semver(pick.version)
        if version is None or (version >= selected and not self._replay_exit(key, selected)):
            self._no_release(key, seen)
        raise RangeRepick(key, pick, seen)

    def _replay_exit(self, key: str, selected: SemVer) -> bool:
        """A locked release a later range excludes leaves replay once and is picked
        fresh, possibly higher (0.1.101); later re-selections only lower it."""
        locked = self._lockfile.get_dependency(key) if self._lockfile else None
        release = _locked_release(locked) if locked is not None else None
        return release is not None and release[0] == selected and key not in self._forced

    def pick(self, key: str) -> RangePick | None:
        """The release a diamond of version ranges resolves to (req-rs-001 clause 1).

        Decided once, from the ranges collected at the package's shallowest reach:
        ``None`` for one range. A locked release every range admits replays with the
        chain that declares its recorded range (no tag listing); otherwise one tag
        listing per package gives the highest release every range admits, and the
        forcing chain is the shallowest, then first, range excluding the lowest higher
        release any range admits. An empty intersection fails closed (clause 2).
        """
        if key in self._forced:
            return self._forced[key]
        if key not in self._picks:
            try:
                self._picks[key] = self._decide(key, self._seen(key))
            except ImmutableRequirementError as exc:
                self._picks[key] = exc
        decided = self._picks[key]
        if isinstance(decided, ImmutableRequirementError):
            raise decided
        return decided

    def _decide(
        self, key: str, ranges: list[_Requirement], *, allow_single: bool = False
    ) -> RangePick | None:
        if len(ranges) < 2 and not allow_single:
            return None
        locked = self._locked_choice(key, ranges)
        if locked is not None or self._frozen:
            return locked
        literals = self._live_literals(key)
        # The tag listing comes from any seen edge to the identity: a literal alone can
        # be the excluding edge when no range is seen yet (differential oracle finding).
        source = (ranges or literals or [None])[0]
        if source is None:
            self._no_release(key, ranges)
        self._release_list(key, source.dependency)
        releases = self._tier(key, ranges)
        # The highest admitted release, scanning from the top (req-rs-014: an equal-
        # precedence build-metadata tie goes to the bytewise-highest full tag).
        # The newest range is checked first: it is the one most likely to exclude, so a
        # long re-selection history stays linear per pass (Copilot range_selection:86).
        ordered = sorted(releases, key=lambda item: (item[0], item[1].encode("ascii")))
        newest_first = ranges[::-1]
        picked = next(
            (
                (v, tag, sha)
                for v, tag, sha in reversed(ordered)
                if all(_admits(r, v) for r in newest_first)
                and all(self._literal_admits(literal, sha) for literal in literals)
            ),
            None,
        )
        if picked is None:
            self._no_release(key, [*ranges, *literals])
        version, tag, sha = picked
        higher = [v for v, *_ in releases if v > version and any(_admits(r, v) for r in ranges)]
        bounding = [r for r in ranges if higher and not _admits(r, min(higher))]
        forcing = (bounding or ranges or literals)[0]  # a literal-only re-selection
        from apm_cli.deps.git_semver_resolver import GitSemverResolver

        return RangePick(
            GitSemverResolver._render_version(version),
            tag,
            forcing.dependency.reference,
            forcing.parent,
            sha=sha,
        )

    def _no_release(self, key: str, ranges: list[_Requirement]) -> None:
        """Clause 2: no release satisfies every range; name each with its chain, marking
        a range a discarded release declared (it still constrains this pick)."""
        current = self._ranges.get(key, [])
        chains = "".join(
            f"\n  {r.chain}"
            + (
                ""
                if r in current or r.dependency.ref_kind != "semver"
                else " (declared by a release no longer selected)"
            )
            for r in ranges
        )
        spelled = ", ".join(dict.fromkeys(r.dependency.reference for r in ranges))
        raise _ranges_conflict(key, chains, f"No release satisfies every range ({spelled}).")

    def seen_ranges(self) -> dict[str, list]:
        """Every range and literal seen per package, carried into a re-selection pass:
        once seen, a literal stays considered like a range (0.1.101 clause 1)."""
        keys = {*self._ranges, *self._carried, *self._literals}
        return {key: [*self._seen(key), *self._live_literals(key)] for key in keys}

    def _locked_choice(self, key: str, ranges: list[_Requirement]) -> RangePick | None:
        """The lock's release when every seen range and literal admits it, however a range
        is spelled: an agreeing pair stays, a mismatched pair is repaired, and no remote
        listing runs (req-lk-009, #6809:843; ``--update`` re-resolves)."""
        locked = self._lockfile.get_dependency(key) if self._lockfile else None
        if not ranges:
            return None  # a literal-only re-selection has no range to attribute (Copilot :489)
        updating = self._updating(ranges[0].dependency)
        if locked is None or (updating and not self._frozen) or not locked.version:
            return None  # an unselected identity replays its lock under `update X` (:497)
        if not locked.resolved_commit:
            return None  # a row without its commit is never a replay: it re-resolves
        if not all(locked.matches_replacement(r.dependency) for r in ranges):
            return None  # another source contract (a fork removed or added) re-resolves
        release = _locked_release(locked)
        if release is None or not all(_admits(r, release[0]) for r in ranges):
            return None
        literals = self._live_literals(key)
        if not all(self._literal_admits(r, locked.resolved_commit or "") for r in literals):
            return None  # a seen literal excludes the locked release: its replay ends
        root = self.root_range(key)
        if root is not None and root != locked.constraint:
            return None  # a root manifest entry is drifted when respelled (req-rs-004)
        # Otherwise a respelled range never re-resolves (#6809:843): the locked release
        # stays and only the constraint/resolved_by pair is repaired.
        chain = next((r for r in ranges if _names_parent(r.parent, locked.resolved_by)), ranges[0])
        from apm_cli.deps.git_semver_resolver import GitSemverResolver

        # The version the admit check judged: a literal row's `version` is its package
        # manifest's, which can differ from its tag's (Copilot :524).
        return RangePick(
            GitSemverResolver._render_version(release[0]),
            release[1],
            chain.dependency.reference,
            chain.parent,
            replayed=True,
            sha=locked.resolved_commit or "",
        )

    def restore_declared(self) -> None:
        """Put back every range a download rewrote to its tag, and drop the pass's pick
        annotations (before a re-selection): a cached manifest keeps its dependency
        objects, so a discarded diamond's pick would otherwise survive (Copilot :533)."""
        for dep, reference in self._declared:
            dep.reference = reference
            _drop_pick(dep)
        for targets, _root_row in self._pinned.values():
            for target in targets:
                _drop_pick(target)

    def root_range(self, key: str) -> str | None:
        """A root entry's recorded range: its FIRST root edge's, in queue order."""
        roots = [r for k, r in self._order if k == key and r.parent is None]
        return roots[0].dependency.reference if roots else None

    def pinned(self, key: str, targets: tuple, root_row: bool) -> None:
        """Remember the refs that record *key*'s pick, for :meth:`finalize`."""
        self._pinned[key] = (targets, root_row)

    def finalize(self) -> None:
        """Record each pinned package's chain from the FINAL resolution only (0.1.101):
        a range from a release a re-selection discarded steers the pick but is never
        recorded. Root rows keep their own range and no resolved_by."""
        for key, (targets, root_row) in self._pinned.items():
            if root_row:
                for target in targets:
                    target.range_constraint = self.root_range(key)
                continue
            final = self._attributable(key)
            pick = self.pick(key) if final else None
            if pick is None:
                continue
            chain = self._final_chain(key, pick, final)
            for target in targets:
                target.range_constraint = chain.dependency.reference
                target.range_parent = chain.parent

    def _attributable(self, key: str) -> list[_Requirement]:
        """Live chains whose parent sits one level above the entry (the nearest-parent
        rule, req-pl-018 (g)): a deeper range constrains the pick, never the record."""
        final = self._ranges.get(key, [])
        nearest = min((r.depth for r in final), default=0)
        return [r for r in final if r.depth == nearest]

    def _final_chain(self, key: str, pick: RangePick, final: list[_Requirement]) -> _Requirement:
        if pick.replayed:
            # Replay repairs the pair from local data: the final chain whose parent the
            # lock names, else the shallowest, then first (no candidate tags).
            locked = self._lockfile.get_dependency(key) if self._lockfile else None
            named = locked.resolved_by if locked is not None else None
            return next((r for r in final if _names_parent(r.parent, named)), final[0])
        version = parse_semver(pick.version)
        # N: the lowest release above the pick that an ATTRIBUTABLE chain admits; a
        # discarded or ghost range never moves the forcing chain (#6809, QL N ruling).
        releases = self._tier(key, self._seen(key))
        higher = [v for v, *_ in releases if v > version and any(_admits(r, v) for r in final)]
        bounding = [r for r in final if higher and not _admits(r, min(higher))]
        return (bounding or final)[0]

    def _tier(self, key: str, ranges: list[_Requirement]) -> list[tuple[SemVer, str, str]]:
        """The resolver's tag policy (GitSemverResolver.resolve): primary-pattern tags
        when one satisfies every range, else the bare-version fallback when one does."""
        listed = self._releases.get(key, [])
        tiers = [
            [(v, t, sha) for v, t, sha, primary in listed if primary is p] for p in (True, False)
        ]
        for tier in tiers:
            if any(all(_admits(r, v) for r in ranges) for v, *_ in tier):
                return tier
        return tiers[0]

    def _live_literals(self, key: str) -> list[_Requirement]:
        """The literal requirements a selection must honour: under the FIFO cutoff only
        those queued before the excluding edge; later ones are discarded unseen (F1')."""
        upto = getattr(self, "_seen_upto", None)
        listed = [r for at, r in self._literals.get(key, []) if upto is None or at <= upto]
        chains = {r.chain for r in listed}
        carried = [
            r
            for r in self._carried.get(key, [])
            if r.dependency.ref_kind != "semver" and r.chain not in chains
        ]
        return [*carried, *listed]

    def _literal_admits(self, literal: _Requirement, sha: str) -> bool:
        """A literal tag or commit admits only the release at its own commit: never an
        equal version at another commit (#6797 round 3). A mutable ref constrains nothing."""
        commit = self._commit(literal)
        return commit is None or (bool(sha) and (sha.startswith(commit) or commit.startswith(sha)))

    def _release_list(self, key: str, dep: DependencyReference) -> list[tuple]:
        """Every semver release tag of *key*'s repository, listed once per run."""
        if key not in self._releases:
            from apm_cli.deps.git_semver_resolver import (
                DEFAULT_TAG_PATTERNS,
                FALLBACK_BARE_PATTERN,
                iter_semver_tags,
            )
            from apm_cli.install.helpers.ref_reuse import git_semver_package_name
            from apm_cli.marketplace.ref_resolver import RemoteRef as TagRef

            if self._resolver is None:
                self._releases[key] = []
                return []
            refs = [
                TagRef(name=f"refs/tags/{remote.name}", sha=remote.commit_sha)
                for remote in self._resolver.list_remote_refs(dep.source_reference)
                if remote.ref_type == GitReferenceType.TAG
            ]
            name = git_semver_package_name(dep)
            # Both tiers; _tier applies the resolver's constraint-aware fallback.
            found = {
                (v, tag, sha, primary)
                for primary, patterns in (
                    (True, DEFAULT_TAG_PATTERNS),
                    (False, (FALLBACK_BARE_PATTERN,)),
                )
                for v, tag, sha, _p in iter_semver_tags(refs, package_name=name, patterns=patterns)
            }
            self._releases[key] = sorted(found, key=lambda item: (item[0], item[1]))
        return self._releases[key]

    def _winning_release(self, node, key: str) -> tuple[Any, tuple[SemVer, str] | None]:
        """The winner and its release; else the materialized node WITH its release.

        Only the winner is downloaded, and its download rewrites the range to a
        tag, changing its id. When that winner has children, a later level
        reselects among the same nodes by live id, and a tag such as ``v1.0.0``
        sorts after an unresolved ``^2.0.0`` or commit pin. The downloaded node is
        the one whose live id is no longer its admission id; it is returned with
        its release, so a pin is checked against the commit it fetched, never a
        fresh lookup of a tag that may have moved (Copilot :266).
        """
        if node is None:
            return None, None
        if getattr(node.dependency_ref, "resolved_reference", None) is None:
            # An unfetched winner (a re-sorted literal) is checked against the release
            # this install materialized, never its own tag (#6891).
            fetched = self._materialized(node, key)
            if fetched is not None:
                return fetched
        selected = self._selected_release(node.dependency_ref)
        if selected is not None:
            return node, selected
        return self._materialized(node, key) or (node, None)

    def _materialized(self, node, key: str) -> tuple[Any, tuple[SemVer, str]] | None:
        """The downloaded node of *key* with its release: the one whose live id is no
        longer its admission id (its download rewrote it)."""
        for admitted_id, other in self._admitted.items():
            dep = other.dependency_ref
            if other is not node and dep.get_unique_key() == key and other.get_id() != admitted_id:
                recovered = self._selected_release(dep)
                if recovered is not None:
                    return other, recovered
        return None

    def _selected_release(self, dep: DependencyReference) -> tuple[SemVer, str] | None:
        reference = dep.reference
        if not reference:
            # No ref: the default branch, which names no release.
            return None
        exact = parse_semver(reference)
        if exact is not None:
            # An exact version, or a range a download rewrote to a bare tag.
            return exact, reference
        if dep.ref_kind == "semver":
            # A diamond pick names its release (tag and commit) whatever the range's
            # spelling: an unknown selection would skip every check (#6797 step 4).
            pick, tag = getattr(dep, "range_pick", None), getattr(dep, "range_tag", None)
            picked = parse_semver(pick) if isinstance(pick, str) else None
            if picked is not None and isinstance(tag, str):
                return picked, tag
            # Not re-resolved this run: the lock replays the release it recorded.
            locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
            if locked is None or locked.constraint != reference:
                return None
            return _locked_release(locked)
        return _tag_release(reference, dep)

    def _check_locked_range(self, key: str) -> None:
        locked = self._lockfile.get_dependency(key) if self._lockfile else None
        if locked is not None:
            # A row without its commit is never a replay: --frozen refuses it, named.
            self._require_locked_commit(self._ranges[key][-1], locked)
        selected = None if locked is None else _locked_release(locked)
        if selected is not None:
            self._require_satisfied(key, *selected, from_lock=True)

    def _require_satisfied(self, key: str, version: SemVer, tag: str, *, from_lock: bool) -> None:
        ranges = self._ranges[key]
        unmet = [r for r in ranges if not satisfies_range(version, r.dependency.reference)]
        if not unmet:
            return
        source = "apm.lock.yaml selects" if from_lock else "Selected"
        chains = "".join(f"\n  {r.chain}" for r in ranges)
        missed = ", ".join(dict.fromkeys(r.dependency.reference for r in unmet))
        detail = f"{source} {tag}, which does not satisfy {missed}."
        raise _ranges_conflict(key, chains, detail, from_lock=from_lock)

    def _require_equal(
        self, first_chain: str, first_commit: str, chain: str, commit: str, key: str
    ) -> None:
        if first_commit != commit:
            advice = (
                IMMUTABLE_REQUIREMENTS_CONFLICT_FROZEN
                if self._frozen
                else IMMUTABLE_REQUIREMENTS_CONFLICT
            )
            raise ImmutableRequirementError(
                f"Cannot resolve {key}: incompatible immutable requirements.\n"
                f"  {first_chain} (commit {first_commit})\n"
                f"  {chain} (commit {commit})\n"
                f"{advice.sentence()}"
            )

    @staticmethod
    def _require_locked_commit(requirement: _Requirement, locked) -> bool:
        """``True`` when the row records a full commit; ``False`` for a replayable proxy
        archive row; otherwise refuse (--frozen never re-resolves a row)."""
        if is_full_revision_pin(locked.resolved_commit):
            return True
        if _replays_locked_proxy_archive(requirement.dependency, locked):
            return False
        raise _frozen_stale(f"apm.lock.yaml has no verifiable commit for {requirement.chain}.")

    def _check_locked(self, requirement: _Requirement) -> None:
        dep = requirement.dependency
        locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
        if locked is None:
            raise _frozen_stale(f"{requirement.chain} is missing from apm.lock.yaml.")
        if not locked.matches_replacement(dep):
            raise _frozen_stale(
                f"selected replacement source for {dep.get_unique_key()} "
                "does not match apm.lock.yaml."
            )
        locked_commit = locked.resolved_commit
        if not self._require_locked_commit(requirement, locked):
            return
        ref_type, ref = parse_git_reference(dep.reference)
        shown_ref = display_ref(locked.resolved_ref) or "HEAD"
        locked_chain = f"apm.lock.yaml -> {dep.get_unique_key()}@{shown_ref}"
        if ref_type == GitReferenceType.COMMIT and not locked_commit.lower().startswith(
            ref.lower()
        ):
            self._require_equal(
                locked_chain,
                locked_commit.lower(),
                requirement.chain,
                ref.lower(),
                dep.get_unique_key(),
            )
        if _locked_ref_matches(dep, locked):
            return
        commit = self._commit(requirement)
        if commit is None:
            return
        self._require_equal(
            locked_chain,
            locked_commit.lower(),
            requirement.chain,
            commit,
            dep.get_unique_key(),
        )

    def _commit(self, requirement: _Requirement, other_chain: str | None = None) -> str | None:
        """Return a proven immutable commit, or None for a mutable Git ref."""
        dep = requirement.dependency
        key = dep.get_resolution_key()
        if key in self._commits:
            return self._commits[key]
        if is_full_revision_pin(dep.reference):
            commit = dep.reference.lower()
        else:
            try:
                commit = self._resolve_commit(dep)
            except (OSError, RuntimeError, ValueError) as exc:
                chains = requirement.chain
                if other_chain is not None:
                    chains += f"\n  {other_chain}"
                raise ImmutableRequirementError(
                    f"Cannot verify immutable requirements:\n  {chains}\n"
                    "Check that the requested refs exist and the repository is accessible, "
                    "then retry. For private repositories, check the authentication guide. "
                    "Different ref names alone do not prove a conflict."
                ) from exc
        self._commits[key] = commit
        return commit

    def _updating(self, dep: DependencyReference) -> bool:
        """Whether this run's update reaches *dep* (the resolver's update scope)."""
        if self._update_scope is not None:
            return self._update_scope(dep)
        return self._update_refs

    def _resolve_commit(self, dep: DependencyReference) -> str | None:
        ref_type, ref = parse_git_reference(dep.reference)
        locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
        if (
            not self._updating(dep)
            and locked
            and locked.matches_replacement(dep)
            and locked.resolved_ref == dep.reference
        ):
            # Replay anchors content even for a named branch; do not rediscover it.
            commit = locked.resolved_commit
            if not is_full_revision_pin(commit):
                raise ValueError("Locked reference has no full commit")
            if ref_type == GitReferenceType.COMMIT and not commit.lower().startswith(ref.lower()):
                raise ValueError("Locked commit does not match the requested prefix")
            return commit.lower()
        if self._resolver is None:
            raise ValueError("No reference resolver is available")
        if ref_type == GitReferenceType.COMMIT:
            commit = self._resolver.resolve_git_reference(dep.source_reference).resolved_commit
            if not is_full_revision_pin(commit) or not commit.lower().startswith(ref.lower()):
                raise ValueError("Resolved commit does not match the requested prefix")
        else:
            source = dep.source_reference
            repo_key = replace(
                source, virtual_path=None, is_virtual=False, alias=None
            ).get_identity()
            if repo_key not in self._remote_refs:
                index: dict[tuple[str, GitReferenceType], list[RemoteRef]] = {}
                for remote in self._resolver.list_remote_refs(source):
                    index.setdefault((remote.name, remote.ref_type), []).append(remote)
                self._remote_refs[repo_key] = index
            refs = self._remote_refs[repo_key]
            explicit_tag = ref.startswith("refs/tags/")
            explicit_branch = ref.startswith("refs/heads/")
            name = ref.removeprefix("refs/tags/").removeprefix("refs/heads/")
            if not explicit_tag and (name, GitReferenceType.BRANCH) in refs:
                return None
            tags = refs.get((name, GitReferenceType.TAG), [])
            if explicit_branch or len(tags) != 1:
                raise ValueError("Requested ref is absent or ambiguous")
            commit = tags[0].commit_sha
        if not is_full_revision_pin(commit):
            raise ValueError("Reference did not resolve to a full commit")
        return commit.lower()


def _names_parent(parent: DependencyReference | None, recorded: str | None) -> bool:
    """Whether a lock's ``resolved_by`` names *parent* (unique key or canonical repo)."""
    if parent is None or not recorded:
        return parent is None and not recorded
    return recorded in {parent.get_unique_key(), parent.canonical_repo_url}


def _admits(requirement: _Requirement, version: SemVer) -> bool:
    """*requirement*'s range admits *version*, a pre-release only under its own opt-in."""
    reference = requirement.dependency.reference
    return satisfies_range(version, reference) and prerelease_allowed(version, reference)


def _tag_release(tag: str, dep: DependencyReference) -> tuple[SemVer, str] | None:
    """The release a literal tag names, read with the resolver's tag patterns."""
    from apm_cli.deps.git_semver_resolver import (
        DEFAULT_TAG_PATTERNS,
        FALLBACK_BARE_PATTERN,
        iter_semver_tags,
    )
    from apm_cli.install.helpers.ref_reuse import git_semver_package_name
    from apm_cli.marketplace.ref_resolver import RemoteRef as TagRef

    tag = tag.removeprefix("refs/tags/")
    matches = iter_semver_tags(
        [TagRef(name=f"refs/tags/{tag}", sha="")],
        package_name=git_semver_package_name(dep),
        patterns=(*DEFAULT_TAG_PATTERNS, FALLBACK_BARE_PATTERN),
    )
    return (matches[0][0], tag) if matches else None


def locked_release_version(locked) -> str | None:
    """The rendered version of the release a lock row recorded (its tag's), never the
    package manifest's ``version`` a literal row carries (Copilot ref_reuse:582)."""
    from apm_cli.deps.git_semver_resolver import GitSemverResolver

    release = _locked_release(locked) if locked is not None else None
    return GitSemverResolver._render_version(release[0]) if release else None


def _locked_release(locked) -> tuple[SemVer, str] | None:
    """The release a lock row recorded: its resolved tag, or a literal tag it resolved."""
    if locked.resolved_tag:
        version = parse_semver(locked.version or "")
        if version is not None:
            return version, locked.resolved_tag
    if locked.resolved_ref and not is_full_revision_pin(locked.resolved_ref):
        # Lock rows written from a literal tag record it in resolved_ref only.
        return _tag_release(locked.resolved_ref, locked.to_dependency_ref())
    return None
