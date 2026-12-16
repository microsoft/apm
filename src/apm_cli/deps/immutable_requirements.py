"""Commit-based admission of immutable edges before single-version hoisting."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from apm_cli.core.remediation import (
    FROZEN_LOCKFILE_STALE,
    IMMUTABLE_REQUIREMENTS_CONFLICT,
    IMMUTABLE_REQUIREMENTS_CONFLICT_FROZEN,
    VERSION_RANGES_CONFLICT,
    VERSION_RANGES_CONFLICT_FROZEN,
)
from apm_cli.marketplace.semver import SemVer, parse_semver, satisfies_range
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


@dataclass(frozen=True)
class _Requirement:
    dependency: DependencyReference
    chain: str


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
    ) -> None:
        self._root_name = root_name
        self._resolver = resolver
        self._lockfile = lockfile
        self._frozen = frozen
        self._update_refs = update_refs
        self._first: dict[str, _Requirement] = {}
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
            or dep.source == "registry"
            or dep.artifactory_prefix
            or not dep.reference
            # A commit inherited from the parent follows the parent's own requirement.
            or dep.pinned_by_parent
        ):
            return
        requirement = _Requirement(replace(dep), self._chain(node))
        key = dep.get_unique_key()
        if dep.ref_kind == "semver":
            self._ranges.setdefault(key, []).append(requirement)
            if self._frozen:
                self._check_locked_range(key)
            return
        first = self._first.setdefault(key, requirement)
        if first.dependency.reference != dep.reference:
            first_commit = self._commit(first, requirement.chain)
            commit = self._commit(requirement, first.chain)
            if first_commit is not None and commit is not None:
                self._require_equal(first.chain, first_commit, requirement.chain, commit, key)
            elif first_commit is None and commit is not None:
                self._first[key] = requirement
        if self._frozen:
            self._check_locked(requirement)

    def _check_inherited_commit(self, dep: DependencyReference, node: DependencyNode) -> None:
        """--frozen: a child fetched at its parent's commit must be locked at that commit.

        Proposed OpenAPM 0.1.93 req-mf-016 clause (e)(2) (#2818): a same-repository
        child comes from its declarer's snapshot, so a lock row recording another
        commit for it is refused, naming both commits.
        """
        if not is_full_revision_pin(dep.reference) or self._lockfile is None:
            return
        locked = self._lockfile.get_dependency(dep.get_unique_key())
        recorded = getattr(locked, "resolved_commit", None)
        if not is_full_revision_pin(recorded):
            return
        inherited, recorded = dep.reference.strip().lower(), recorded.strip().lower()
        if inherited != recorded:
            raise ImmutableRequirementError(
                f"--frozen: {self._chain(node)} is fetched at its parent's commit {inherited}, "
                f"but apm.lock.yaml records it at {recorded}. {FROZEN_LOCKFILE_STALE.sentence()}"
            )

    def _chain(self, node: DependencyNode) -> str:
        parts = []
        current: DependencyNode | None = node
        while current is not None:
            edge = current.dependency_ref
            parts.append(f"{edge.get_unique_key()}@{edge.reference or 'HEAD'}")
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
        for key in self._ranges:
            node = nodes.get(winner_ids.get(key, ""))
            if node is None:
                continue
            selected = self._selected_release(node.dependency_ref) or self._materialized_release(
                key
            )
            if selected is not None:
                self._require_satisfied(key, *selected, from_lock=False)

    def _materialized_release(self, key: str) -> tuple[SemVer, str] | None:
        """The release a download selected for *key*, if selection later moved off it.

        Only the winner is downloaded, and its download rewrites the range to a
        tag, changing its id. When that winner has children, a later level
        reselects among the same nodes by live id, and a tag such as ``v1.0.0``
        sorts after an unresolved ``^2.0.0``. The downloaded node is the one
        whose live id is no longer its admission id.
        """
        for admitted_id, node in self._admitted.items():
            dep = node.dependency_ref
            if dep.get_unique_key() == key and node.get_id() != admitted_id:
                selected = self._selected_release(dep)
                if selected is not None:
                    return selected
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
            # Not re-resolved this run: the lock replays the release it recorded.
            locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
            if locked is None or locked.constraint != reference:
                return None
            return _locked_release(locked)
        return _tag_release(reference, dep)

    def _check_locked_range(self, key: str) -> None:
        locked = self._lockfile.get_dependency(key) if self._lockfile else None
        selected = None if locked is None else _locked_release(locked)
        if selected is not None:
            self._require_satisfied(key, *selected, from_lock=True)

    def _require_satisfied(self, key: str, version: SemVer, tag: str, *, from_lock: bool) -> None:
        ranges = self._ranges[key]
        unmet = [r for r in ranges if not satisfies_range(version, r.dependency.reference)]
        if not unmet:
            return
        source = "apm.lock.yaml selects" if from_lock else "Selected"
        advice = VERSION_RANGES_CONFLICT_FROZEN if from_lock else VERSION_RANGES_CONFLICT
        chains = "".join(f"\n  {r.chain}" for r in ranges)
        missed = ", ".join(dict.fromkeys(r.dependency.reference for r in unmet))
        raise ImmutableRequirementError(
            f"Cannot resolve {key}: conflicting version ranges.{chains}\n"
            f"{source} {tag}, which does not satisfy {missed}. "
            "APM does not substitute one requirement for another.\n"
            f"{advice.sentence()}"
        )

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

    def _check_locked(self, requirement: _Requirement) -> None:
        dep = requirement.dependency
        locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
        if locked is None:
            raise ImmutableRequirementError(
                f"--frozen: {requirement.chain} is missing from apm.lock.yaml. "
                f"{FROZEN_LOCKFILE_STALE.sentence()}"
            )
        if not locked.matches_replacement(dep):
            raise ImmutableRequirementError(
                f"--frozen: selected replacement source for {dep.get_unique_key()} "
                f"does not match apm.lock.yaml. {FROZEN_LOCKFILE_STALE.sentence()}"
            )
        locked_commit = locked.resolved_commit
        if not is_full_revision_pin(locked_commit):
            if _replays_locked_proxy_archive(dep, locked):
                return
            raise ImmutableRequirementError(
                f"--frozen: apm.lock.yaml has no verifiable commit for {requirement.chain}. "
                f"{FROZEN_LOCKFILE_STALE.sentence()}"
            )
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

    def _resolve_commit(self, dep: DependencyReference) -> str | None:
        ref_type, ref = parse_git_reference(dep.reference)
        locked = self._lockfile.get_dependency(dep.get_unique_key()) if self._lockfile else None
        if (
            not self._update_refs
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
