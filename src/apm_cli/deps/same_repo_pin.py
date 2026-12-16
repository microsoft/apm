"""Remote identity and commit of a remote package's same-repository dependency (#5525).

A remote package may list files of its own repository (``./prompts/x.prompt.md``).
The resolver expands each into a virtual dependency on the parent's repository.
That child must come from the same snapshot as its parent: it is fetched at the
commit the parent resolved at, so the commit its lock row records is the commit
its bytes came from. :func:`same_repo_child_reference` names that commit, or the
parent's selector where only the child's identity is needed; an install fetches
through :func:`pin_same_repo_child`, which refuses a child without a full commit.

Which declarer may name a local path at all is decided here too (req-mf-016,
proposed OpenAPM 0.1.93 clause (e), #2818): by the kind of reference the
declaring package was fetched through, never by a string its metadata carries.
A refusal states a fixed reason and code, never a filesystem location.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from enum import Enum
from typing import TYPE_CHECKING, Any

from ..utils.path_security import PathTraversalError
from .revision_pins import is_full_revision_pin

if TYPE_CHECKING:
    from ..models.apm_package import DependencyReference
    from .lockfile import LockFile


class DeclarerKind(Enum):
    """The kind of reference a package that declares a ``path:`` entry was fetched through."""

    PROJECT = "project"
    LOCAL = "local"
    REGISTRY = "registry"
    GIT = "git"
    UNKNOWN = "unknown"


def declarer_kind(
    parent_dep: DependencyReference | None, *, declared_by_package: bool
) -> DeclarerKind:
    """Classify the declarer of a ``path:`` entry by the reference it was fetched through.

    No reference is the root project only when no declaring package is named
    either; a package without the reference it came through is of unknown kind.
    """
    if parent_dep is None:
        return DeclarerKind.UNKNOWN if declared_by_package else DeclarerKind.PROJECT
    if parent_dep.is_local or parent_dep.source == "local":
        return DeclarerKind.LOCAL
    if parent_dep.source == "registry":
        return DeclarerKind.REGISTRY
    if parent_dep.source in (None, "git") and "/" in (parent_dep.repo_url or ""):
        return DeclarerKind.GIT
    return DeclarerKind.UNKNOWN


def names_consumer_paths(kind: DeclarerKind) -> bool:
    """True when a declarer of *kind* may name paths on the consumer's filesystem."""
    return kind in (DeclarerKind.PROJECT, DeclarerKind.LOCAL)


class RemotePathRefusal(PathTraversalError):
    """A refused remote-declared ``path:`` entry, with a reason that names no location."""

    def __init__(self, reason: str, code: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


REGISTRY_DECLARER = ("registry packages cannot declare same-repo local paths", "registry-declarer")
UNKNOWN_DECLARER = (
    "the declaring package was not fetched through a git reference",
    "unknown-declarer",
)
NO_GIT_PARENT = ("remote local dependency has no eligible git parent", "no-git-parent")
NO_PATH = ("remote local dependency has no path", "no-path")
ABSOLUTE_PATH = ("absolute paths inside remote packages are not allowed", "absolute-path")
OUTSIDE_REPOSITORY = (
    "the path resolves outside the declaring package's repository",
    "outside-repository",
)
NO_RESOLVED_COMMIT = (
    "the declaring package's commit is not known, so the path cannot be fetched "
    "from the same snapshot",
    "no-resolved-commit",
)
ORIGIN_UNREACHABLE = (
    "the declaring package's origin could not be reached to resolve its ref to a "
    "commit, so the path cannot be fetched from the same snapshot",
    "origin-unreachable",
)


def refusal_detail(exc: Exception) -> str:
    """The fixed diagnostic detail for a refusal; a path guard's own message is never shown.

    A child refused for want of a commit carries the one command that pins it.
    """
    reason, code = (
        (exc.reason, exc.code) if isinstance(exc, RemotePathRefusal) else OUTSIDE_REPOSITORY
    )
    detail = f"{reason} (reason: {code})."
    if code == NO_RESOLVED_COMMIT[1]:
        from ..core.remediation import SAME_REPO_CHILD_UNPINNED

        detail += " " + SAME_REPO_CHILD_UNPINNED.sentence()
    return detail


def inherit_remote_parent_fields(
    parent_dep: DependencyReference,
    child_dep: DependencyReference,
    *,
    virtual_path: str | None,
    reference: str | None,
    is_virtual: bool,
    pinned_by_parent: bool = False,
) -> DependencyReference:
    """Return *child_dep* with remote identity inherited from *parent_dep*."""
    return replace(
        child_dep,
        repo_url=parent_dep.repo_url,
        host=parent_dep.host,
        host_type=parent_dep.host_type,
        port=parent_dep.port,
        explicit_scheme=parent_dep.explicit_scheme,
        ssh_user=parent_dep.ssh_user,
        ado_organization=parent_dep.ado_organization,
        ado_project=parent_dep.ado_project,
        ado_repo=parent_dep.ado_repo,
        artifactory_prefix=parent_dep.artifactory_prefix,
        is_insecure=parent_dep.is_insecure,
        allow_insecure=parent_dep.allow_insecure,
        source=parent_dep.source,
        registry_name=None,
        reference=reference,
        virtual_path=virtual_path,
        is_virtual=is_virtual,
        is_parent_repo_inheritance=False,
        is_local=False,
        local_path=None,
        pinned_by_parent=pinned_by_parent,
        fetch_commit=None,
    )


def _full_commit(resolved: Any) -> str | None:
    commit = getattr(resolved, "resolved_commit", None)
    return commit.strip().lower() if is_full_revision_pin(commit) else None


def same_repo_child_reference(
    parent_dep: DependencyReference,
    existing_lockfile: LockFile | None,
    *,
    refresh: Callable[[DependencyReference], Any] | None = None,
) -> str | None:
    """Return the ref a same-repository child of *parent_dep* is fetched at.

    In order: the commit the parent was fetched at in this run; under an
    update that selects the parent (*refresh* given), the commit its selector
    resolves to now, recorded on the parent so its own fetch uses it; else
    the parent lock row's commit while the parent's selector (a ref, or a
    semver range) is unchanged.
    Otherwise the parent's selector, so the child stays unpinned.
    """
    commit = _full_commit(getattr(parent_dep, "resolved_reference", None))
    if commit:
        # The parent's later fetch (drift.build_download_ref) must come from
        # the commit its children are pinned to, not the lock or a moved ref.
        parent_dep.fetch_commit = commit
        return commit
    if refresh is not None:
        if is_full_revision_pin(parent_dep.reference):
            return parent_dep.reference.strip().lower()
        try:
            resolved = refresh(parent_dep)
        except Exception as exc:
            _raise_unless_unresolved(exc)
            return parent_dep.reference
        commit = _full_commit(resolved)
        if commit:
            # The parent's own update fetch uses this commit too (drift.build_download_ref).
            parent_dep.resolved_reference = resolved
            parent_dep.fetch_commit = commit
        return commit or parent_dep.reference
    locked = (
        existing_lockfile.get_dependency(parent_dep.get_unique_key())
        if existing_lockfile is not None
        else None
    )
    if (
        locked is not None
        and locked.source not in {"local", "registry"}
        and (
            parent_dep.reference == locked.resolved_ref
            or (locked.constraint is not None and parent_dep.reference == locked.constraint)
        )
        and is_full_revision_pin(locked.resolved_commit)
    ):
        return locked.resolved_commit.strip().lower()
    return parent_dep.reference


def pin_same_repo_child(child: DependencyReference) -> DependencyReference:
    """Return *child* when it is fetched at a full commit of its declarer, or refuse it.

    The declarer's manifest was read at the commit its fetch or its lock row
    records; a commit resolved only now could differ from that snapshot, so a
    child without one is refused rather than fetched at a moving selector.
    """
    if is_full_revision_pin(child.reference):
        return child
    raise RemotePathRefusal(*NO_RESOLVED_COMMIT)


def _raise_unless_unresolved(exc: Exception) -> None:
    """Re-raise an update's ref-resolution failure that is not a plain miss.

    An authentication failure re-raises as the auth resolver reported it, so it is
    never hidden behind an unknown commit; a transport failure (offline, TLS,
    throttled) refuses the child naming the origin as unreachable. Anything else,
    such as a ref the origin does not list, returns so the child stays unpinned
    and is refused. The cause's text, which can name URLs, is never shown.
    """
    from ..core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    outcome = classify_auth_outcome(error=exc)
    if outcome.is_auth_failure:
        raise exc
    if outcome.kind in (AuthOutcomeKind.NETWORK, AuthOutcomeKind.TLS, AuthOutcomeKind.THROTTLED):
        raise RemotePathRefusal(*ORIGIN_UNREACHABLE) from exc
