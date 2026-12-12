"""Git reference resolution.

Resolves user-supplied refs (branch / tag / commit SHA / unspecified)
to a concrete :class:`ResolvedReference` and enumerates remote refs
without cloning. Splits three concerns out of the
:class:`GitHubPackageDownloader` monolith:

1. **Cheap SHA resolution** for GitHub-family hosts via the commits API
   (``GET /repos/.../commits/{ref}`` with ``Accept: application/vnd.github.sha``).
2. **List remote refs** via ``git ls-remote --tags --heads`` with the
   ADO bearer-fallback dance handled by ``AuthResolver``.
3. **Resolve a ref to a SHA** via clone-and-introspect (shallow first,
   then full clone fallback) when the cheap path does not apply.

Design pattern: **Strategy**, exposed through a single :class:`Facade`
(:class:`GitReferenceResolver`).

The resolver holds a reference to the surrounding downloader (a
``DownloaderContext`` Protocol) so it can reuse shared infrastructure
(auth env, transport-aware clone, ls-remote parsing helpers) without
duplicating that code. This mirrors the existing ``DownloadDelegate``
pattern.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from ..core.auth_chain import AdoAuthChainExhaustedError
from ..core.auth_outcome import (
    AuthOutcomeKind,
    RepositoryNotFoundError,
    classify_auth_outcome,
    is_repository_not_found,
)
from ..core.host_providers import bare_host
from ..models.apm_package import (
    DependencyReference,
    GitReferenceType,
    RemoteRef,
    ResolvedReference,
)
from ..models.dependency.host_virtual import (
    dependency_repository_owner,
    repository_owner,
    repository_path_segments,
)
from ..utils.git_env import get_git_executable, git_subprocess_error_text
from ..utils.github_host import (
    InvalidGitHubHostError,
    default_host,
    is_github_hostname,
)
from .git_lazy import git_command_error, loaded_git_module, new_git_command_error
from .git_remote_ops import (
    HEAD_LISTING_PATTERNS,
    RefListing,
    default_branch,
    exact_branch_or_tag_sha,
    validate_ls_remote_tag_output,
)
from .github_rate_limit import (
    CommitResolutionThrottledError,
    GitHubThrottleError,
    non_auth_failure_advice,
    raise_for_github_throttle,
)
from .transport_selection import ProtocolPreference, initial_transport_scheme

if TYPE_CHECKING:
    import requests

    from ..core.auth import AuthResolver
    from .transport_selection import TransportSelector


# ---------------------------------------------------------------------------
# Downloader collaboration contract
# ---------------------------------------------------------------------------


class _DownloaderContext(Protocol):
    """The slice of :class:`GitHubPackageDownloader` the resolver needs.

    Kept duck-typed (``Protocol``) so tests can inject a minimal stub
    without instantiating the full downloader.
    """

    auth_resolver: AuthResolver
    git_env: dict
    shared_clone_cache: object | None
    _protocol_pref: ProtocolPreference
    _transport_selector: TransportSelector

    def _resolve_dep_token(self, dep_ref: DependencyReference | None = ...) -> str | None: ...
    def _resolve_dep_auth_ctx(self, dep_ref: DependencyReference | None = ...): ...
    def _build_noninteractive_git_env(
        self,
        *,
        preserve_config_isolation: bool = ...,
        suppress_credential_helpers: bool = ...,
    ) -> dict: ...
    def _build_repo_url(
        self,
        repo_url_base: str,
        *,
        use_ssh: bool = ...,
        dep_ref: DependencyReference,
    ) -> str: ...
    def _clone_with_fallback(self, *args, **kwargs): ...
    def _sanitize_git_error(self, error_message: str) -> str: ...
    def _resilient_get(
        self,
        url: str,
        headers: dict[str, str],
        timeout: int = ...,
        max_retries: int = ...,
        *,
        allow_netrc: bool = ...,
    ) -> requests.Response: ...
    def _parse_ls_remote_output(self, output: str) -> list[RemoteRef]: ...
    def _sort_remote_refs(self, refs: list[RemoteRef]) -> list[RemoteRef]: ...
    def _parse_artifactory_base_url(self) -> tuple | None: ...
    def _should_use_artifactory_proxy(self, dep_ref: DependencyReference) -> bool: ...


class NotAGitEndpointError(RuntimeError):
    """A clone that answered but holds no commit (#5620).

    Git falls back to the dumb-HTTP protocol when ``info/refs`` answers 200
    with a body that is not a ref advertisement (an HTML login or proxy
    page), and the clone comes back empty.
    """


def _raise_if_empty_clone(host: _DownloaderContext, temp_dir: Path, dep_ref) -> None:
    """Raise the named error when a fresh clone holds no ref at all (#5620).

    Only a clone with no refs is named: one that has refs but no usable
    ``HEAD`` (a dangling default-branch symref) keeps its own error.
    """
    from ..utils.git_env import get_git_executable, git_subprocess_env, run_git_text

    try:
        listed = run_git_text(
            [get_git_executable(), "-C", str(temp_dir), "for-each-ref", "--count=1"],
            capture_output=True,
            timeout=30,
            check=False,
            env=git_subprocess_env(host.git_env),
        )
    except (OSError, subprocess.SubprocessError):
        return
    if listed.returncode != 0 or (listed.stdout or "").strip():
        return
    from .git_remote_ops import not_git_endpoint_message

    where = dep_ref.host or default_host()
    if dep_ref.port:
        where = f"{where}:{dep_ref.port}"
    raise NotAGitEndpointError(
        not_git_endpoint_message(str(dep_ref), where, dep_ref.repo_url, empty_clone=True)
    )


def _require_cloned_commit(host: _DownloaderContext, temp_dir: Path, dep_ref) -> str:
    """The HEAD commit of a fresh clone; the named error when the clone holds no ref."""
    from ..utils.git_env import git_worktree_head

    try:
        return git_worktree_head(temp_dir, env=host.git_env)
    except subprocess.CalledProcessError:
        _raise_if_empty_clone(host, temp_dir, dep_ref)
        raise


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def throttle_repository_key(dep_ref: DependencyReference) -> tuple[str, str]:
    """``(host[:port], repository)`` identity an unresolved commit is recorded under."""
    host = (dep_ref.host or default_host() or "").lower()
    if dep_ref.port:
        host = f"{host}:{dep_ref.port}"
    try:
        # Host-specific normalization: case-distinct repositories on a
        # case-sensitive host keep distinct keys.
        repo = dep_ref.canonical_repo_url or ""
    except Exception:
        repo = str(dep_ref.repo_url or "")
    return host, str(repo).removesuffix(".git")


def _throttle_fallback_names(ref: str) -> tuple[str, ...]:
    """Listing names that answer *ref*, in the order Git resolves them.

    ``HEAD`` (an undeclared ref) is the origin's default branch (#5560). A
    ``heads/x`` or ``tags/x`` name follows gitrevisions(7): ``refs/<ref>``,
    then ``refs/tags/<ref>``, then ``refs/heads/<ref>``; the first that exists wins.
    """
    if ref == "HEAD":
        return ("HEAD",)
    if ref.startswith(("heads/", "tags/")):
        return (f"refs/{ref}", f"refs/tags/{ref}", f"refs/heads/{ref}")
    return (ref,)


def _throttle_recovery_host(dep_ref: DependencyReference, throttle: GitHubThrottleError) -> bool:
    """Whether a throttled commits API on this host recovers through ``git ls-remote``.

    Public github.com without a port (#5552), or any host whose throttle came
    from the dependency's own git host (GHE Cloud and GHES, #5567; GitLab,
    #5552). APM records a throttle under the git host the listing contacts
    (``core/host_providers.github_api_base`` maps GHE API hosts back). A
    throttle on another host fails closed.
    """
    throttled = (throttle.host or "").lower()
    if throttled == "github.com":
        return not dep_ref.port
    dep_host = (dep_ref.host or default_host() or "").lower()
    return bool(throttled) and throttled == dep_host


class _UnreadableCommitsAnswer(RuntimeError):
    """A 200 commits-API answer that names no commit (#5552)."""


def _indeterminate_cause(exc: BaseException, host: str) -> str | None:
    """Why a commits-API failure says nothing about the ref, or ``None`` when it does.

    A server error, no answer at all (connection reset, unreachable, timeout)
    or a body cut short, undecodable or naming no commit. A 404 (and any other
    4xx) is an answer.
    """
    import requests

    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return f"{host} returned HTTP {status}; retry later" if status >= 500 else None
    chain = (exc, exc.__cause__, exc.__context__)
    unreadable = f"{host} returned an unreadable answer; retry later"
    if any(isinstance(current, _UnreadableCommitsAnswer) for current in chain):
        return unreadable
    if any(
        isinstance(current, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))
        for current in chain
    ):
        return f"could not reach the {host} API; check proxy access to {host}"
    if any(isinstance(current, requests.exceptions.RequestException) for current in chain):
        return unreadable
    return None


_THROTTLE_REMEDY = (
    "the GitHub API rate limit is exhausted; set APM_GITHUB_AUTH_FIRST=1 to "
    "authenticate GitHub API calls up front, or retry after the rate limit resets"
)
_RETRY = "the API rate limit is exhausted; retry after the rate limit resets"


_LISTING_MEMO = "commit-resolution-listings"
# The identity of every listing APM sends no credential with (anonymous
# REST fallback, git with credential helpers only, SSH keys): one entry.
_NO_CREDENTIAL = "none"
# A baseline listing whose credential is not known yet: resolving it only to
# key the memo would defeat lazy resolution (#5672), so the entry is keyed by
# the credential that produces it.
_PENDING = "pending"
# Shape tag of a memoized listing: branches, tags and the HEAD symref (#5560).
_HEAD_LISTING = "symref"

# The branch an unpinned Artifactory route is assumed to serve when it cannot
# report its default branch (the named Artifactory lockfile exclusion, #5560).
ASSUMED_ARTIFACTORY_BRANCH = "main"


def _listing_origin(dep_ref: DependencyReference, protocol_pref) -> tuple:
    """``(repository key, effective origin)`` a listing answers for.

    The same repository over another transport, SSH user or provider is
    another endpoint, with its own listing.
    """
    origin = (
        initial_transport_scheme(dep_ref, protocol_pref),
        getattr(dep_ref, "ssh_user", None) or "",
        bool(getattr(dep_ref, "is_insecure", False)),
        str(getattr(dep_ref, "host_type", None) or ""),
    )
    return throttle_repository_key(dep_ref), origin


def listed_origin_commits(dep_ref: DependencyReference, protocol_pref) -> frozenset[str]:
    """Commits this run's commit-resolution listings saw at *dep_ref*'s origin.

    Branch and tag tips of successful listings of the same repository and
    effective origin (any credential state), from the command's invocation
    memo; empty outside a command or before any listing. Commit admission
    reads it so one run lists one origin once (#5552).
    """
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo(_LISTING_MEMO)
    if not memo:
        return frozenset()
    prefix = _listing_origin(dep_ref, protocol_pref)
    commits: set[str] = set()
    for key, listed in list(memo.items()):
        if key[0] == "lock" or tuple(key[:2]) != prefix or not isinstance(listed, list):
            continue
        commits.update(ref.commit_sha.lower() for ref in listed if ref.commit_sha)
    return frozenset(commits)


# Per-process key for credential identities: a memo dump cannot confirm a
# guessed token (#5605 auth N1).
_IDENTITY_KEY = os.urandom(32)


def _note(presented: list | None, identity: str) -> None:
    """Report the producing credential's identity to a listing memo that asked."""
    if presented is not None:
        presented.append(identity)


def _primary_identity(transport_attempt, remote_url: str, dep_token: str | None) -> str:
    """What a direct (unchained) listing presented: an SSH route, a token, or none."""
    if transport_attempt.scheme == "ssh":
        return _ssh_identity(transport_attempt.effective_url or remote_url)
    if dep_token and transport_attempt.use_token:
        return _token_identity(dep_token)
    return _NO_CREDENTIAL


def _presented_identity(token: object) -> str:
    """Memo identity of what an attempt sent: the token's keyed digest, or none."""
    return _token_identity(token) if token else _NO_CREDENTIAL


def _ssh_identity(url: str) -> str:
    """``ssh:<user>`` of an SSH remote (``user@host:path`` or ``ssh://user@host/path``)."""
    from urllib.parse import urlsplit

    if "://" in url:
        user = urlsplit(url).username or ""
    else:
        user = url.split("@", 1)[0] if "@" in url.split(":", 1)[0] else ""
    return f"ssh:{user}"


def _token_identity(token: object) -> str:
    """A credential's memo identity: a keyed digest (HMAC-SHA256), never the token itself."""
    import hashlib
    import hmac

    digest = hmac.new(_IDENTITY_KEY, str(token).encode("utf-8"), hashlib.sha256)
    return "token:" + digest.hexdigest()[:16]


def _listed_commit(dep_ref: DependencyReference, ref: str, listed: list[RemoteRef]) -> str:
    """The commit a listing names for *ref* (``heads/x``, ``tags/x``, or a name).

    Raises:
        RuntimeError: The listing names no branch or tag for *ref*, or it is
            ambiguous.
    """
    records = [
        (
            remote.commit_sha,
            f"refs/{'heads' if remote.ref_type == GitReferenceType.BRANCH else 'tags'}/"
            f"{remote.name}",
        )
        for remote in listed
    ]
    known = {name for _sha, name in records}
    names = _throttle_fallback_names(ref)
    if names == ("HEAD",):
        head = getattr(listed, "default_branch_commit", None)
        if head and re.match(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$", head):
            return head
        raise RuntimeError("it names no default branch (HEAD)")
    for name in names:
        wanted = {name} if name.startswith("refs/") else {f"refs/heads/{name}", f"refs/tags/{name}"}
        if not wanted & known:
            continue
        sha = exact_branch_or_tag_sha(records, name, str(dep_ref.repo_url))
        if re.match(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$", (sha or "").lower()):
            return sha.lower()
    raise RuntimeError(f"it lists no branch or tag named {' or '.join(names)}")


def _diagnostic_reason(exc: BaseException) -> str:
    """One sanitized line for an error message: no token, no URL userinfo."""
    from ..utils.git_credential_origin import GitCredentialOriginError
    from ..utils.git_env import redact_git_diagnostic

    text = " ".join(redact_git_diagnostic(str(exc) or type(exc).__name__).split())
    if isinstance(exc, GitCredentialOriginError):
        return text  # both hosts and the remedy, never cut
    return text if len(text) <= 300 else f"{text[:297]}..."


def _git_answer_is_challenge(exc: BaseException, host_kind: str) -> bool:
    """Whether git's own answer to the listing was an auth challenge or a not-found.

    The listing wraps git's failure (with auth advice) in a RuntimeError, and
    git's error may have been raised while an earlier commits-API refusal was
    handled; classify git's answer alone, never the advice or that refusal.
    """
    import copy

    answer = exc.__cause__ or exc
    try:
        answer = copy.copy(answer)
        answer.__cause__ = answer.__context__ = None
    except Exception:
        return False
    outcome = classify_auth_outcome(host_kind=host_kind, error=answer, credential_presented=True)
    # A challenge, or git's own "repository not found" (missing or private alike).
    return outcome.is_auth_failure or outcome.kind is AuthOutcomeKind.NOT_FOUND


def _inaccessible_remedy(
    dep_ref: DependencyReference, exc: BaseException, auth_resolver, *, ssh: bool
) -> str | None:
    """The one "not found or not accessible" reason when the listing could not see
    the repository (AUTH D1 2(d)); wording from the shared remedy owner.

    "Without a credential" only when APM presented none: the dependency's handle
    (peeked, never resolved) holds no token. SSH routes and generic hosts let
    git's own keys or helpers answer, so they keep "with the credentials tried".
    """
    from ..core.host_providers import classify_host_provider
    from ..core.token_manager import inaccessible_repository_message

    host = dep_ref.host or default_host()
    provider = classify_host_provider(host, host_type=dep_ref.host_type)
    if not isinstance(exc, RepositoryNotFoundError) and not _git_answer_is_challenge(
        exc, provider.kind
    ):
        return None
    presented = ssh or provider.kind == "generic"
    if not presented:
        ctx = auth_resolver.credential_for_dep(dep_ref).peek()
        presented = bool(ctx is not None and ctx.token)
    return inaccessible_repository_message(
        dep_ref.repo_url, host, dep_ref.host_type, credential_presented=presented
    )


class GitReferenceResolver:
    """Resolve and enumerate Git references for an APM dependency."""

    def __init__(self, host: _DownloaderContext) -> None:
        self._host = host
        # Repositories whose commits-API resolution failed indeterminately
        # this run (throttle, 5xx, unreadable body, unreachable GitHub API),
        # with the remedy to print. The lockfile
        # owner refuses rows for them that lack ``resolved_commit`` (#5552).
        self._unresolved: dict[tuple[str, str], str] = {}
        self._unresolved_lock = threading.Lock()
        # Successful commit-resolution listings, keyed by (repository,
        # credential state): one ls-remote per repository per run (#5552).
        self._listings: dict[object, object] = {}
        self._listing_lock = threading.Lock()
        # Unpinned Artifactory routes: one resolution and one warning per dependency.
        self._unpinned_routes: dict[str, tuple[str, str | None]] = {}
        self._unpinned_lock = threading.Lock()

    def unresolved_commit_repositories(self) -> Mapping[tuple[str, str], str]:
        """Repository key (see :func:`throttle_repository_key`) -> remedy, left without a commit."""
        with self._unresolved_lock:
            return MappingProxyType(dict(self._unresolved))

    # -- list_remote_refs ----------------------------------------------

    def list_remote_refs(
        self,
        dep_ref: DependencyReference,
        *,
        include_head: bool = False,
        presented: list | None = None,
    ) -> list[RemoteRef]:
        """Enumerate remote tags and branches without cloning.

        Uses ``git ls-remote --tags --heads`` for all git hosts (GitHub,
        Azure DevOps, GitLab, generic). Artifactory dependencies return
        an empty list (no git repo), as do all dependencies when
        registry-only mode (``PROXY_REGISTRY_ONLY``) is active. With
        *include_head* the same listing also reads the ``HEAD`` symref; the
        result's ``default_branch_commit`` is the default branch tip (#5560).
        """
        return self._list_remote_refs(
            dep_ref, include_heads=True, include_head=include_head, presented=presented
        )

    def list_remote_refs_reusing(
        self,
        dep_ref: DependencyReference,
        attempt: tuple[str | None, object],
        *,
        include_head: bool = False,
        presented: list | None = None,
    ) -> list[RemoteRef]:
        """Enumerate branches and tags with a prior attempt's credential state, resolving none.

        Used after a commits-API throttle (#5552): *attempt* is the throttled
        call's ``(token, AuthContext or None)``. A token builds its env like the
        token listing branch (``git_env_for_context``), so the rewrite
        validator still rejects a cross-origin ``insteadOf``; with none, public
        github.com HTTPS keeps its anonymous-first chain (a credential only
        after a classified Git auth challenge, #3185) and every other
        transport (an ``insteadOf`` SSH rewrite) runs credential-free.
        """
        return self._list_remote_refs(
            dep_ref,
            include_heads=True,
            reuse_attempt=attempt,
            include_head=include_head,
            presented=presented,
        )

    def list_remote_tag_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
        """Enumerate remote tags only, preserving annotated-tag metadata."""
        return self._list_remote_refs(dep_ref, include_heads=False)

    def _listing_plan(
        self,
        dep_ref: DependencyReference,
        anonymous_plan,
        rewrite_candidate: str,
        *,
        anonymous: bool,
        reuse_attempt: tuple[str | None, object] | None,
    ):
        """``(token, auth_ctx, transport_plan)`` for a listing; resolves only when not reused."""
        host = self._host
        if anonymous:
            return None, None, anonymous_plan
        if reuse_attempt is not None:
            dep_token, dep_auth_ctx = reuse_attempt
        else:
            dep_token = host._resolve_dep_token(dep_ref)
            dep_auth_ctx = host._resolve_dep_auth_ctx(dep_ref)
        transport_plan = host._transport_selector.select(
            dep_ref=dep_ref,
            cli_pref=host._protocol_pref,
            allow_fallback=False,
            has_token=bool(dep_token),
            candidate_url=rewrite_candidate,
        )
        return dep_token, dep_auth_ctx, transport_plan

    def _token_git_env(
        self, dep_ref: DependencyReference, dep_token: str, dep_auth_ctx
    ) -> dict[str, str]:
        """The Git env that carries *dep_token* (or its resolved context) for a listing."""
        host = self._host
        if dep_auth_ctx is not None:
            return host.auth_resolver.git_env_for_context(dep_auth_ctx, base_env=host.git_env)
        dep_host = dep_ref.host or default_host()
        classified = host.auth_resolver.classify_host(
            dep_host or default_host(),
            port=dep_ref.port,
            host_type=dep_ref.host_type,
        )
        fallback_kind = "github" if is_github_hostname(dep_host or "") else "generic"
        return host.auth_resolver._build_git_env(
            dep_token,
            host_kind=getattr(classified, "kind", fallback_kind),
            base_env=host.git_env,
        )

    def _listing_git_env(
        self,
        dep_ref: DependencyReference,
        transport_attempt,
        dep_token: str | None,
        dep_auth_ctx,
        *,
        reuse_attempt: tuple[str | None, object] | None,
        rewrite_candidate: str,
    ) -> dict[str, str]:
        """The git env of a listing that is not the public github.com anonymous leg."""
        host = self._host
        if transport_attempt.scheme == "ssh":
            from ..utils.git_env import clear_git_auth_env

            ls_env = host._build_noninteractive_git_env()
            clear_git_auth_env(ls_env)
            ls_env.pop("GIT_ASKPASS", None)
            return ls_env
        if dep_token and transport_attempt.use_token:
            return self._token_git_env(dep_ref, dep_token, dep_auth_ctx)
        if dep_ref.is_azure_devops():
            if reuse_attempt is not None:
                raise RuntimeError("Azure DevOps listing needs a credential lookup")
            ado_context = dep_auth_ctx or host.auth_resolver.resolve_for_dep(dep_ref)
            return host.auth_resolver.git_env_for_remote(
                ado_context,
                transport_attempt.effective_url or rewrite_candidate,
                base_env=host.git_env,
            )
        return host._build_noninteractive_git_env(
            preserve_config_isolation=bool(getattr(dep_ref, "is_insecure", False)),
            suppress_credential_helpers=reuse_attempt is not None
            or bool(getattr(dep_ref, "is_insecure", False)),
        )

    def _list_remote_refs(
        self,
        dep_ref: DependencyReference,
        *,
        include_heads: bool,
        reuse_attempt: tuple[str | None, object] | None = None,
        include_head: bool = False,
        presented: list | None = None,
    ) -> list[RemoteRef]:
        """Enumerate remote tags, optionally including branch heads and the HEAD symref.

        *presented*, when given, receives the memo identity of the credential
        the answering attempt actually presented, after any URL rewrite: an
        SSH route (``ssh:<user>``), the keyed digest of the token, or the
        credential-free identity, so the run's listing memo keys the result
        by its producing credential.
        """
        host = self._host

        if dep_ref.is_artifactory():
            return []

        from .egress_route import EgressSurface, is_refused

        if is_refused(EgressSurface.SOURCE_ENUMERATION):
            # PROXY_REGISTRY_ONLY=1: the proxy is the only sanctioned source,
            # so skip the direct ls-remote against the upstream host. Mirrors
            # the is_artifactory() short-circuit above: a registry-only
            # dependency has no git remote we are permitted to enumerate.
            return []

        is_ado = dep_ref.is_azure_devops()
        repo_url_base = dep_ref.repo_url
        candidate_uses_ssh = initial_transport_scheme(dep_ref, host._protocol_pref) == "ssh"
        rewrite_candidate = host._build_repo_url(
            repo_url_base,
            use_ssh=candidate_uses_ssh,
            dep_ref=dep_ref,
        )
        anonymous_plan = host._transport_selector.select(
            dep_ref=dep_ref,
            cli_pref=host._protocol_pref,
            allow_fallback=False,
            has_token=False,
            candidate_url=rewrite_candidate,
        )
        dep_host = dep_ref.host or default_host()
        reused_token = reuse_attempt[0] if reuse_attempt is not None else None
        public_github_https_first = bool(
            reused_token is None
            and not dep_ref.is_insecure
            and anonymous_plan.attempts
            and anonymous_plan.attempts[0].scheme == "https"
            and host.auth_resolver.uses_public_github_anonymous_first(
                dep_host,
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            )
            is True
        )
        dep_token, dep_auth_ctx, transport_plan = self._listing_plan(
            dep_ref,
            anonymous_plan,
            rewrite_candidate,
            anonymous=public_github_https_first,
            reuse_attempt=reuse_attempt,
        )
        transport_attempt = transport_plan.attempts[0]
        use_ssh = transport_attempt.scheme == "ssh"

        remote_url = ""
        ls_env = (
            {}
            if public_github_https_first
            else self._listing_git_env(
                dep_ref,
                transport_attempt,
                dep_token,
                dep_auth_ctx,
                reuse_attempt=reuse_attempt,
                rewrite_candidate=rewrite_candidate,
            )
        )

        if transport_attempt.requested_url is not None:
            remote_url = transport_attempt.requested_url
        elif not public_github_https_first:
            remote_url = host._build_repo_url(
                repo_url_base,
                use_ssh=use_ssh,
                dep_ref=dep_ref,
            )

        # Keep the GitPython object as a test seam. The network call itself
        # routes through the direct-subprocess owner unless a test replaces
        # this method.
        from . import github_downloader as _gd

        # Read ``git`` from the module dict: a test double or an already
        # loaded GitPython is honoured, but this probe never imports GitPython.
        _git_cls = getattr(getattr(loaded_git_module(vars(_gd)), "cmd", None), "Git", None)
        g = _git_cls() if _git_cls is not None else None
        ls_args = ("--tags", "--heads") if include_heads else ("--tags",)
        patterns: tuple[str, ...] = ()
        if include_head:
            # One listing names the branches, the tags and the default branch.
            ls_args, patterns = ("--symref",), HEAD_LISTING_PATTERNS
        head_kwarg = {"head": True} if include_head else {}

        def _run_remote(url: str, env: dict[str, str]) -> str:
            if g is not None and type(g).__module__.startswith("unittest.mock"):
                return g.ls_remote(*ls_args, url, *patterns, env=env)
            from ..utils.git_env import git_remote_refs

            result = git_remote_refs(url, *patterns, env=env, options=ls_args)
            if result.returncode != 0:
                # auth-delegated: try_with_fallback (or the caller's resolved
                # context) selects this environment.
                raise new_git_command_error(
                    [get_git_executable(), "ls-remote", *ls_args, url],
                    result.returncode,
                    stderr=result.stderr,
                )
            return result.stdout

        def _primary_op():
            try:
                if g is None or not type(g).__module__.startswith("unittest.mock"):
                    from .anonymous_ref_listing import list_refs_authenticated

                    listed = list_refs_authenticated(
                        remote_url, include_heads=include_heads, env=ls_env, **head_kwarg
                    )
                    if listed is not None:
                        return ("ok", listed)
                output = _run_remote(remote_url, ls_env)
                return ("ok", output)
            except git_command_error() as exc:
                return ("err", exc)

        ado_chain = is_ado and not use_ssh
        ado_attempts = None
        if public_github_https_first:

            def _public_github_op(
                token: str | None,
                git_env: dict[str, str],
            ) -> tuple[str, str]:
                public_url = host._build_repo_url(
                    repo_url_base,
                    use_ssh=False,
                    dep_ref=dep_ref,
                )
                if token is None and not (
                    g is not None and type(g).__module__.startswith("unittest.mock")
                ):
                    # The anonymous attempt only: answered in process when git's
                    # request is provably identical; otherwise git runs as before.
                    from .anonymous_ref_listing import list_refs_anonymously

                    listed = list_refs_anonymously(
                        public_url, include_heads=include_heads, env=git_env, **head_kwarg
                    )
                    if listed is not None:
                        _note(presented, _NO_CREDENTIAL)
                        return ("ok", listed)
                output = _run_remote(public_url, git_env)
                _note(presented, _presented_identity(token))
                return ("ok", output)

            org = repository_owner(repo_url_base)
            try:
                outcome = host.auth_resolver.try_with_fallback(
                    dep_host,
                    _public_github_op,
                    org=org,
                    port=dep_ref.port,
                    path=dep_ref.repo_url,
                    host_type=dep_ref.host_type,
                    unauth_first=True,
                    base_env=host.git_env,
                )
            except (git_command_error(), OSError, GitHubThrottleError) as exc:
                outcome = ("err", exc)
        elif ado_chain:

            def _ado_op(_token: str | None, git_env: dict[str, str]) -> tuple[str, str]:
                # auth-delegated: try_with_fallback walks PAT -> az bearer ->
                # path-scoped helper and classifies each failure.
                output = _run_remote(remote_url, git_env)
                _note(presented, _presented_identity(_token))
                return ("ok", output)

            try:
                outcome = host.auth_resolver.try_with_fallback(
                    dep_host,
                    _ado_op,
                    org=dependency_repository_owner(dep_ref),
                    port=dep_ref.port,
                    path=dep_ref.repo_url,
                    host_type=dep_ref.host_type,
                    remote_url=transport_attempt.effective_url or remote_url,
                    base_env=host.git_env,
                )
            except (git_command_error(), OSError, AdoAuthChainExhaustedError) as exc:
                outcome = ("err", exc)
            ado_attempts = getattr(outcome[1], "attempts", None) if outcome[0] == "err" else None
        else:
            outcome = _primary_op()
            if outcome[0] == "ok":
                _note(presented, _primary_identity(transport_attempt, remote_url, dep_token))

        if outcome[0] == "ok":
            if not include_heads:
                validate_ls_remote_tag_output(outcome[1])
            refs = host._parse_ls_remote_output(outcome[1])
            if include_head:
                branch = default_branch(outcome[1])
                return RefListing(
                    host._sort_remote_refs(refs),
                    branch[1] if branch else None,
                    branch[0] if branch else None,
                )
            return host._sort_remote_refs(refs)
        from ..utils.git_credential_origin import GitCredentialOriginError, refusal_in

        refusal = refusal_in(" ".join(str(outcome[1]).split()))
        if refusal:
            # A move to another host: the typed refusal leads, named in full.
            raise GitCredentialOriginError(refusal) from outcome[1]
        if reuse_attempt is not None:
            # No auth diagnostics: building them may resolve a credential.
            raise RuntimeError(host._sanitize_git_error(str(outcome[1])))

        e = outcome[1]
        dep_host = dep_ref.host
        is_github = is_github_hostname(dep_host) if dep_host else True
        is_generic = not is_ado and not is_github

        ref_kind = "remote refs" if include_heads else "remote tags"
        if is_repository_not_found(e):
            raise RepositoryNotFoundError(
                host.auth_resolver.build_not_found_message(
                    dep_host or default_host(),
                    repo_url_base,
                    dependency_repository_owner(dep_ref),
                    port=dep_ref.port,
                    host_type=dep_ref.host_type,
                )
            ) from e
        error_msg = f"Failed to list {ref_kind} for {repo_url_base}. "
        if (
            public_github_https_first
            and not classify_auth_outcome(
                host_kind="github",
                error=e,
                anonymous_leg=True,
            ).is_auth_failure
        ):
            error_msg += non_auth_failure_advice(e, dep_host or default_host())
        elif is_generic:
            if dep_host:
                host_info = host.auth_resolver.classify_host(dep_host, port=dep_ref.port)
                host_name = host_info.display_name
            else:
                host_name = "the target host"
            error_msg += (
                f"For private repositories on {host_name}, configure SSH keys "
                f"or a git credential helper. "
                f"APM delegates authentication to git for non-GitHub/ADO hosts."
            )
        else:
            target_host = dep_host or default_host()
            org = (
                dependency_repository_owner(dep_ref) if dep_ref else repository_owner(repo_url_base)
            )
            error_msg += host.auth_resolver.build_error_context(
                target_host,
                "list refs",
                org=org,
                port=dep_ref.port if dep_ref else None,
                dep_url=dep_ref.repo_url if dep_ref else None,
                attempts=ado_attempts,
            )

        sanitized = host._sanitize_git_error(git_subprocess_error_text(e))
        error_msg += f" Last error: {sanitized}"
        raise RuntimeError(error_msg) from e

    # -- resolve_commit_sha_for_ref ------------------------------------

    def commits_api_available(self, dep_ref: DependencyReference) -> bool:
        """Whether the cheap tier serves *dep_ref*: a commits API host over HTTPS.

        Makes no request. The resolver tier reads branch and tag names from the
        origin's ref listing only where it would otherwise ask the commits API,
        so other hosts and SSH keep the clone-based resolution. Registry-only
        mode is enforced by the listing and the commits API themselves.
        """
        from .host_backends import backend_for

        host = self._host
        try:
            if dep_ref.is_artifactory() or dep_ref.is_azure_devops():
                return False
            if initial_transport_scheme(dep_ref, host._protocol_pref) != "https":
                return False
            if len(repository_path_segments(dep_ref.repo_url)) < 2:
                return False
            fallback = dep_ref.host or default_host()
            backend = backend_for(dep_ref, host.auth_resolver, fallback_host=fallback)
            return backend.build_commits_api_url(dep_ref, "HEAD") is not None
        except InvalidGitHubHostError:
            raise
        except Exception:
            return False

    def resolve_commit_sha_for_ref(self, dep_ref: DependencyReference, ref: str) -> str | None:
        """Resolve a Git ref to a 40-char SHA via the cheap GitHub commits API.

        Returns the SHA on success, or ``None`` on any failure (404,
        network, non-GitHub host, unexpected body shape, etc.).
        Failures are swallowed so callers can still record the ref name.
        Registry-only mode (``PROXY_REGISTRY_ONLY``) returns ``None``
        without a request; an already-full SHA is still passed through.
        """
        host = self._host

        try:
            # Named exclusion: an Artifactory route, explicit or transparent
            # (the configured proxy serves the dependency), has no Git origin
            # to list (#5552); it keeps the warn-and-lock row.
            if dep_ref.is_artifactory() or (
                host._parse_artifactory_base_url() and host._should_use_artifactory_proxy(dep_ref)
            ):
                return None
        except Exception:
            return None

        target_host = dep_ref.host or default_host()

        if re.match(r"^[a-f0-9]{40}$", ref.lower() or ""):
            return ref.lower()

        from .egress_route import EgressSurface, is_refused

        if is_refused(EgressSurface.SOURCE_ENUMERATION):
            # PROXY_REGISTRY_ONLY=1: the commits API is on the upstream host,
            # which the mode forbids contacting. Callers already treat None
            # as "keep the ref name" and fall through to proxy resolution.
            return None

        try:
            if len(repository_path_segments(dep_ref.repo_url)) < 2:
                return None
        except AttributeError:
            return None

        from .host_backends import backend_for, commits_api_sha

        backend = backend_for(dep_ref, host.auth_resolver, fallback_host=target_host)
        if initial_transport_scheme(dep_ref, host._protocol_pref) == "ssh":
            api_url = None
        else:
            api_url = backend.build_commits_api_url(dep_ref, ref)
        if api_url is None:
            # No commits API (generic Git, Azure DevOps) or an SSH remote:
            # the origin's own ref listing names the commit (#5552).
            return self._resolve_by_listing(
                dep_ref,
                ref,
                f"git ls-remote on {target_host} failed; check access to {target_host}",
            )

        org = dependency_repository_owner(dep_ref)

        # (token, AuthContext or None) of each REST attempt, for the listing.
        attempts: list[tuple[str | None, object]] = []
        auth_first_ctx: list[object] = []

        def _request(token: str | None, _git_env: dict[str, str]) -> str | None:
            attempts.append((token, auth_first_ctx[0] if auth_first_ctx else None))
            from ..core.auth import AuthResolver

            if backend.kind == "gitlab":
                headers: dict[str, str] = {"Accept": "application/json"}
                headers.update(AuthResolver.gitlab_rest_headers(token))
            else:
                headers = {"Accept": "application/vnd.github.sha"}
                headers.update(AuthResolver.github_rest_headers(token))
            # A token-bearing request uses the credential-scoped session, so
            # the credential never follows a redirect to another origin.
            response = host._resilient_get(
                api_url,
                headers=headers,
                timeout=10,
                max_retries=1,
                allow_netrc=not token,
            )
            if response.status_code != 200:
                # A body-only secondary limit is a throttle too: it must not
                # read as an auth challenge that unlocks a credential (#5552).
                raise_for_github_throttle(response, target_host, read_body=backend.is_github_family)
                error = RuntimeError(f"Commits API returned HTTP {response.status_code}")
                error.status_code = response.status_code
                raise error
            sha = commits_api_sha(backend, response.text)
            if sha is None:
                raise _UnreadableCommitsAnswer("the commits API answer names no commit")
            return sha

        try:
            if (
                host.auth_resolver.uses_public_github_anonymous_first(
                    target_host,
                    port=dep_ref.port,
                    host_type=dep_ref.host_type,
                )
                is True
            ):
                return host.auth_resolver.try_with_fallback(
                    target_host,
                    _request,
                    org=org,
                    port=dep_ref.port,
                    path=dep_ref.repo_url,
                    host_type=dep_ref.host_type,
                    unauth_first=True,
                )
            # The dependency's shared scope: one resolution per command (#5672).
            file_ctx = host.auth_resolver.credential_for_dep(dep_ref).context()
            auth_first_ctx.append(file_ctx)
            return _request(file_ctx.token, file_ctx.git_env)
        except GitHubThrottleError as throttle:
            # #5552: on a GitHub-class host a throttle is indeterminate, never
            # "no commit": resolve through the ref listing (not the REST quota)
            # or fail closed. Other backends keep today's warn-and-lock.
            return self._resolve_after_throttle(
                dep_ref, ref, throttle, attempt=attempts[-1] if attempts else (None, None)
            )
        except Exception as exc:
            cause = _indeterminate_cause(exc, target_host)
            status = getattr(exc, "status_code", None)
            if cause is None and not dep_ref.reference and status == 404:
                # The default branch is not ``main`` (for example ``master``):
                # the listing names the branch the file download falls back to.
                cause = f"{target_host} has no commit for the default branch; check the repository"
            if cause is None and isinstance(status, int) and 400 <= status < 500 and status != 404:
                # A refusal (401, 403, 410, 422, ...) names no commit, yet Git
                # may still fetch the file with its own credentials: the
                # listing names the commit or the repository is recorded, so
                # no row locks without it (#5552 every host).
                cause = f"{target_host} refused the commits API (HTTP {status}); check access"
            if cause is None:
                return None
            # No usable API answer: the host's own listing, with the
            # credential an install without the API would use.
            return self._resolve_by_listing(dep_ref, ref, cause)

    def unpinned_artifactory_ref(self, dep_ref: DependencyReference) -> tuple[str, str | None]:
        """``(fetch_ref, commit)`` for an unpinned dependency on an Artifactory route.

        Artifactory exposes no default branch. A single file on a transparent
        proxy route already asked its Git origin's commits API for its commit;
        it asks for ``HEAD`` (:meth:`resolve_commit_sha_for_ref`) and fetches
        that commit. Every other route, or one that cannot answer, fetches
        :data:`ASSUMED_ARTIFACTORY_BRANCH` under the named Artifactory lockfile
        exclusion and warns once per dependency, naming the assumption and the
        remedy. No route gains a request.
        """
        key = str(dep_ref)
        with self._unpinned_lock:
            known = self._unpinned_routes.get(key)
        if known is not None:
            return known
        asks_origin = not dep_ref.is_artifactory() and dep_ref.is_virtual_file() is True
        sha = (self.resolve_commit_sha_for_ref(dep_ref, "HEAD") if asks_origin else None) or ""
        sha = sha.lower()
        commit = sha if re.match(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$", sha) else None
        answer = (commit, commit) if commit else (ASSUMED_ARTIFACTORY_BRANCH, None)
        with self._unpinned_lock:
            first = key not in self._unpinned_routes
            answer = self._unpinned_routes.setdefault(key, answer)
        if first and answer[1] is None:
            from ..utils.console import _rich_warning

            _rich_warning(
                f"{key}: Artifactory does not report the default branch; assuming "
                f"'{ASSUMED_ARTIFACTORY_BRANCH}'. Pin #<ref> to choose the branch.",
                symbol="warning",
            )
        return answer

    def _record_unresolved(self, dep_ref: DependencyReference, remedy: str) -> None:
        with self._unresolved_lock:
            self._unresolved.setdefault(throttle_repository_key(dep_ref), remedy)

    def _resolve_after_throttle(
        self,
        dep_ref: DependencyReference,
        ref: str,
        throttle: GitHubThrottleError,
        *,
        attempt: tuple[str | None, object],
    ) -> str:
        """The commit *ref* names, from ``git ls-remote`` after a commits-API throttle.

        The listing goes through :meth:`list_remote_refs`, the owner of its
        auth: anonymous first on public github.com, a credential only after a
        classified Git auth challenge (#3185). A throttle alone never resolves
        one. Never returns ``None``: an unresolved ref raises
        :class:`CommitResolutionThrottledError`.
        """

        def unresolved(reason: str) -> CommitResolutionThrottledError:
            # APM_GITHUB_AUTH_FIRST only changes public github.com; GHE Cloud
            # and GHES already authenticate up front.
            throttled_host = bare_host(throttle.host or "")
            auth_first_applies = attempt[0] is None and throttled_host == "github.com"
            self._record_unresolved(dep_ref, _THROTTLE_REMEDY if auth_first_applies else _RETRY)
            return CommitResolutionThrottledError(
                str(dep_ref),
                ref,
                throttle,
                reason,
                anonymous=auth_first_applies,
            )

        if not _throttle_recovery_host(dep_ref, throttle):
            raise unresolved("no git ls-remote fallback is attempted for this host")
        try:
            listed = self._memoized_listing(dep_ref, attempt)
            return _listed_commit(dep_ref, ref, listed)
        except Exception as exc:
            raise unresolved(_diagnostic_reason(exc)) from exc

    def _resolve_by_listing(
        self, dep_ref: DependencyReference, ref: str, remedy: str
    ) -> str | None:
        """The commit *ref* names, from the origin's ref listing (no usable commits API).

        The listing uses the dependency's normal, no-fault credential resolution
        through :meth:`list_remote_refs` (Azure DevOps keeps its chain; SSH its
        own keys). On failure the repository is recorded, so the lock-write
        backstop refuses a row without its commit, and ``None`` is returned.
        """
        try:
            listed = self._memoized_listing(dep_ref, None)
            return _listed_commit(dep_ref, ref, listed)
        except Exception as exc:
            from ..utils.git_credential_origin import GitCredentialOriginError

            reason = _diagnostic_reason(exc)
            # A cross-host refusal leads: both hosts and the remedy, as is.
            if isinstance(exc, GitCredentialOriginError):
                self._record_unresolved(dep_ref, reason)
            else:
                inaccessible = _inaccessible_remedy(
                    dep_ref,
                    exc,
                    self._host.auth_resolver,
                    ssh=initial_transport_scheme(dep_ref, self._host._protocol_pref) == "ssh",
                )
                self._record_unresolved(
                    dep_ref, inaccessible or f"{remedy} (git ls-remote: {reason})"
                )
            return None

    def memoized_remote_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
        """:meth:`list_remote_refs` through the run's listing memo (one ls-remote per origin).

        The commits-API tier's exact listing and commit admission read
        branches and tags here, so a package and the files of its repository
        share one listing per run (#5552).
        """
        return self._memoized_listing(dep_ref, None)

    def _credential_identity(
        self,
        dep_ref: DependencyReference,
        attempt: tuple[str | None, object] | None,
    ) -> tuple[str, bool]:
        """``(identity, chained)`` of the credential a listing of *dep_ref* would present first.

        The identity is a keyed digest of the token APM presents, or
        :data:`_NO_CREDENTIAL` when APM presents none (credential-free REST
        fallback, git with its own helpers only, SSH keys): it never depends
        on the call path. *chained* is true when the listing may move to
        another credential after a challenge (the public github.com
        anonymous-first chain, the Azure DevOps PAT -> bearer -> helper
        chain); the memo then keys the result by the credential that
        actually produced it.
        """
        host = self._host
        if initial_transport_scheme(dep_ref, host._protocol_pref) == "ssh":
            return _NO_CREDENTIAL, False
        public_first = (
            not getattr(dep_ref, "is_insecure", False)
            and host.auth_resolver.uses_public_github_anonymous_first(
                dep_ref.host or default_host(),
                port=dep_ref.port,
                host_type=dep_ref.host_type,
            )
            is True
        )
        if attempt is not None:
            if attempt[0]:
                return _token_identity(attempt[0]), False
            return _NO_CREDENTIAL, public_first
        if public_first:
            return _NO_CREDENTIAL, True
        generic = getattr(host, "_is_generic_dependency_host", None)
        if generic is not None and generic(dep_ref) is True:
            # Generic hosts never get an APM token; git's own helpers answer.
            return _NO_CREDENTIAL, False
        # Never resolve only to key the memo (#5672): a credential the auth
        # cache already holds names the entry; otherwise the listing's own
        # producer does.
        known = self._dep_token_identity_if_cached(dep_ref)
        if known is None:
            return _PENDING, True
        return known, bool(dep_ref.is_azure_devops())

    def _dep_token_identity_if_cached(self, dep_ref: DependencyReference) -> str | None:
        """Identity of the credential ``resolve_for_dep`` would return, only if already cached.

        Peeks the dependency's shared credential handle, so it never resolves
        anything new.
        """
        try:
            ctx = self._host.auth_resolver.credential_for_dep(dep_ref).peek()
        except Exception:
            return None
        if ctx is None:
            return None
        return _token_identity(ctx.token) if ctx.token else _NO_CREDENTIAL

    def _chain_token_identity(self, dep_ref: DependencyReference) -> str | None:
        """Identity of the token the public anonymous-first chain escalates to, if already known.

        Reads only the auth resolver's cache for the scope the chain resolves
        (never a new resolution): ``None`` when nothing is cached or the
        cached context carries no token.
        """
        auth = self._host.auth_resolver
        scope = {
            "port": dep_ref.port,
            "host_type": dep_ref.host_type,
            "path": dep_ref.repo_url,
        }
        host = dep_ref.host or default_host()
        org = repository_owner(dep_ref.repo_url)
        try:
            token = getattr(auth.cached_context(host, org, **scope), "token", None)
        except Exception:
            return None
        return _token_identity(token) if token else None

    def _memoized_listing(
        self,
        dep_ref: DependencyReference,
        attempt: tuple[str | None, object] | None,
        *,
        peek: bool = False,
    ) -> list[RemoteRef] | None:
        """One listing per (repository, endpoint, credential presented) per run; successes only.

        The memo is the command's invocation memo, shared by every downloader of
        the run (resolve, validation, install), or this resolver's own outside a
        command. Each listing is stored under the credential that PRODUCED it,
        after any URL rewrite (:meth:`_list_remote_refs` reports it): an SSH
        route, a token's keyed digest, or the credential-free identity. A
        lookup reads, in chain order, only entries of credentials it would
        present itself without any new resolution:

        - the SSH route this origin's listings take (``insteadOf``), where APM
          presents no credential;
        - its own identity, and for a chain the credential it escalates to
          (the auth cache's token for public github.com; the producer an
          Azure DevOps chain from the same starting credential reached);
        - for a credentialed lookup, a successful credential-free listing of
          the same origin (a safe downgrade-read, regent R86b; never the
          reverse).

        An entry is never upgraded or overwritten. A failure is not kept, so
        a later genuine auth challenge can still escalate.
        """
        from ..core.invocation_memo import invocation_memo

        # Every memoized listing also reads the HEAD symref (#5560): the shape
        # is part of the key, so a plain listing is never served from here.
        origin = (*_listing_origin(dep_ref, self._host._protocol_pref), _HEAD_LISTING)
        identity, chained = self._credential_identity(dep_ref, attempt)
        public_chain = chained and identity == _NO_CREDENTIAL
        key = (*origin, identity)
        free_key = (*origin, _NO_CREDENTIAL)
        memo = invocation_memo(_LISTING_MEMO)
        listings = self._listings if memo is None else memo

        def candidates() -> list[tuple]:
            # A pending identity is named as soon as the auth cache holds it
            # (another lookup's listing resolved it): read, never resolve.
            current = (
                identity if identity != _PENDING else self._dep_token_identity_if_cached(dep_ref)
            )
            found = []
            route = listings.get(("route", *origin))
            if route:
                found.append((*origin, route))
            if current is not None:
                found.append((*origin, current))
            if chained and attempt is None:
                if public_chain:
                    escalated = self._chain_token_identity(dep_ref)
                    if escalated:
                        found.append((*origin, escalated))
                elif current is not None:
                    produced = listings.get(("chain", *origin, current))
                    if produced:
                        found.append((*origin, produced))
            return found

        def cached_answer():
            for candidate in candidates():
                hit = listings.get(candidate)
                if hit is not None:
                    return hit
            return None

        with self._listing_lock:
            # dict.setdefault is atomic, so resolvers sharing the run's memo
            # agree on one lock per key.
            key_lock = listings.setdefault(("lock", key), threading.Lock())
            free_lock = listings.setdefault(("lock", free_key), threading.Lock())
            # One listing of an origin at a time, in any credential state, so a
            # lookup that only reads (``peek``) sees one in flight once it ends.
            origin_lock = listings.setdefault(("origin-lock", *origin), threading.RLock())
        cached = cached_answer()
        if cached is not None:
            return cached
        if key != free_key:
            # Safe downgrade-read (regent R86b): a credentialed lookup may reuse
            # a successful credential-free listing of the same origin; waiting
            # on its lock lets an in-flight one finish first. Never the reverse.
            with free_lock:
                cached = listings.get(free_key)
            if cached is not None:
                return cached
        if peek:
            with origin_lock:
                cached = cached_answer()
                if cached is None and key != free_key:
                    cached = listings.get(free_key)
            return cached
        with origin_lock, key_lock:
            cached = cached_answer()
            if cached is not None:
                return cached
            presented: list = []
            listed = (
                self.list_remote_refs(dep_ref, include_head=True, presented=presented)
                if attempt is None
                else self.list_remote_refs_reusing(
                    dep_ref, attempt, include_head=True, presented=presented
                )
            )
            if not presented:
                # The producing credential is unknown (a replaced listing
                # seam): a chain keeps nothing, any other lookup its own key.
                if not chained:
                    listings.setdefault(key, listed)
                return listed
            producer = presented[-1]
            listings.setdefault((*origin, producer), listed)
            if producer.startswith("ssh:"):
                listings.setdefault(("route", *origin), producer)
            # The listing has resolved what it needed: a pending identity is
            # now in the auth cache and can alias its producer.
            starting = (
                identity if identity != _PENDING else self._dep_token_identity_if_cached(dep_ref)
            )
            if chained and starting is not None and starting != producer:
                listings.setdefault(("chain", *origin, starting), producer)
            return listed

    # -- resolve (clone-and-introspect) --------------------------------

    def resolve(self, repo_ref: str | DependencyReference) -> ResolvedReference:
        """Resolve a Git reference (branch/tag/commit) to a specific commit SHA."""
        from ..config import get_apm_temp_dir
        from .github_downloader import _rmtree

        host = self._host

        if isinstance(repo_ref, DependencyReference):
            dep_ref = repo_ref
        else:
            try:
                dep_ref = DependencyReference.parse(repo_ref)
            except ValueError as e:
                raise ValueError(f"Invalid repository reference '{repo_ref}': {e}")  # noqa: B904

        ref = dep_ref.reference or None
        original_ref_str = str(dep_ref)

        # Artifactory: no git repo to query, return ref-based resolution
        if dep_ref.is_artifactory() or (
            host._parse_artifactory_base_url() and host._should_use_artifactory_proxy(dep_ref)
        ):
            effective_ref, commit = (ref, None) if ref else self.unpinned_artifactory_ref(dep_ref)
            is_commit = re.match(r"^[a-f0-9]{7,40}$", effective_ref.lower()) is not None
            return ResolvedReference(
                original_ref=original_ref_str,
                ref_type=GitReferenceType.COMMIT if is_commit else GitReferenceType.BRANCH,
                resolved_commit=commit,
                ref_name=effective_ref,
            )

        # Semver range resolution: enumerate remote tags, pick the highest match.
        # Non-semver refs fall through to the existing branch/commit/clone path.
        if ref:
            from ..deps.registry.semver import is_semver_range, pick_best

            if is_semver_range(ref):
                remote_refs = self.list_remote_refs(dep_ref)
                # Build version-string -> (tag_name, sha) map.
                # Strip the common 'v' prefix (e.g. 'v1.2.3' -> '1.2.3').
                candidates: dict[str, tuple[str, str]] = {}
                for rr in remote_refs:
                    if rr.ref_type != GitReferenceType.TAG:
                        continue
                    raw_tag = rr.name
                    version_str = raw_tag[1:] if raw_tag.startswith("v") else raw_tag
                    from ..marketplace.semver import parse_semver

                    if parse_semver(version_str) is not None:
                        candidates[version_str] = (raw_tag, rr.commit_sha)
                best_version = pick_best(ref, list(candidates.keys()))
                if best_version is None:
                    available = sorted(candidates.keys())[:10]
                    raise ValueError(
                        f"No git tag in {dep_ref.repo_url!r} satisfies semver range {ref!r}. "
                        f"Available semver tags: {available}"
                    )
                best_tag, best_sha = candidates[best_version]
                return ResolvedReference(
                    original_ref=ref,
                    ref_type=GitReferenceType.TAG,
                    ref_name=best_tag,
                    resolved_commit=best_sha,
                )

        if not ref:
            listed = self._listed_default_branch(dep_ref)
            if listed is not None:
                branch_name, commit = listed
                return ResolvedReference(
                    original_ref=original_ref_str,
                    ref_type=GitReferenceType.BRANCH,
                    resolved_commit=commit,
                    ref_name=branch_name,
                )

        is_likely_commit = bool(ref) and re.match(r"^[a-f0-9]{7,40}$", ref.lower()) is not None

        temp_dir = None
        try:
            temp_dir = Path(tempfile.mkdtemp(dir=get_apm_temp_dir()))

            if is_likely_commit:
                cloned = False
                try:
                    host._clone_with_fallback(
                        dep_ref.repo_url, temp_dir, progress_reporter=None, dep_ref=dep_ref
                    )
                    cloned = True
                    from ..utils.git_env import git_resolve_commit

                    ref_type = GitReferenceType.COMMIT
                    resolved_commit = git_resolve_commit(temp_dir, ref, env=host.git_env)
                    ref_name = ref
                except Exception as e:
                    if cloned:
                        _raise_if_empty_clone(host, temp_dir, dep_ref)
                    sanitized_error = host._sanitize_git_error(git_subprocess_error_text(e))
                    raise ValueError(  # noqa: B904
                        f"Could not resolve commit '{ref}' in repository "
                        f"{dep_ref.repo_url}: {sanitized_error}"
                    )
            else:
                shallow = None
                if not (ref or "").startswith("refs/"):
                    try:
                        shallow = self._resolve_shallow(dep_ref, ref, temp_dir)
                    except NotAGitEndpointError:
                        raise
                    except (git_command_error(), RuntimeError):
                        # The clone engine reports a failed plan as RuntimeError.
                        shallow = None
                if shallow is not None:
                    ref_type, resolved_commit, ref_name = shallow
                else:
                    try:
                        host._clone_with_fallback(
                            dep_ref.repo_url, temp_dir, progress_reporter=None, dep_ref=dep_ref
                        )
                        try:
                            ref_type, resolved_commit = self._resolve_in_clone(
                                temp_dir, ref, dep_ref
                            )
                            ref_name = ref
                        except Exception as e:
                            _raise_if_empty_clone(host, temp_dir, dep_ref)
                            sanitized_error = host._sanitize_git_error(git_subprocess_error_text(e))
                            raise ValueError(  # noqa: B904
                                f"Could not resolve reference '{ref}' in repository "
                                f"{dep_ref.repo_url}: {sanitized_error}"
                            )

                    except git_command_error() as e:
                        if "Authentication failed" in str(
                            e
                        ) or "remote: Repository not found" in str(e):
                            error_msg = f"Failed to clone repository {dep_ref.repo_url}. "
                            target_host = dep_ref.host or default_host()
                            org = dependency_repository_owner(dep_ref)
                            error_msg += host.auth_resolver.build_error_context(
                                target_host,
                                "resolve reference",
                                org=org,
                                port=dep_ref.port,
                                dep_url=dep_ref.repo_url,
                            )
                            raise RuntimeError(error_msg)  # noqa: B904
                        else:
                            sanitized_error = host._sanitize_git_error(git_subprocess_error_text(e))
                            raise RuntimeError(  # noqa: B904
                                f"Failed to clone repository {dep_ref.repo_url}: {sanitized_error}"
                            )

        finally:
            if temp_dir and temp_dir.exists():
                _rmtree(temp_dir)

        return ResolvedReference(
            original_ref=original_ref_str,
            ref_type=ref_type,
            resolved_commit=resolved_commit,
            ref_name=ref_name,
        )

    def _listed_default_branch(self, dep_ref: DependencyReference) -> tuple[str, str] | None:
        """``(branch, commit)`` of the default branch from the run's ref listing (#6014).

        The same memoized ``ls-remote --symref`` listing named refs and commit
        admission read, so resolving the default branch clones nothing and the
        commit is one this run listed at the origin. ``None`` (the shallow-clone
        path decides, and names its failure) when the origin cannot be listed
        or its ``HEAD`` names no listed branch. A typed refusal (a cross-host
        move, a non-git endpoint) is raised as is: no second contact.
        """
        from ..utils.git_credential_origin import GitCredentialOriginError

        try:
            listed = self._origin_listing(dep_ref, None)
        except (GitCredentialOriginError, NotAGitEndpointError):
            raise
        except Exception:
            return None
        commit = getattr(listed, "default_branch_commit", None)
        name = getattr(listed, "default_branch_name", None)
        if not name or not commit or not re.match(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$", commit):
            return None
        return name, commit

    def _origin_listing(
        self,
        dep_ref: DependencyReference,
        attempt: tuple[str | None, object] | None,
    ) -> list[RemoteRef]:
        """The run's listing of *dep_ref*'s origin for its default branch (#6014).

        First a read only: a listing this lookup may read in its own
        credential state (or a credential-free one, R86b) that another lookup
        of the origin made or is making (the memo's per-origin lock) is
        reused, so a file listed first is never listed again. Otherwise, on a
        host whose repositories may be public and whose chain does not already
        start anonymously (GitLab, a generic host), the origin is listed
        credential-free, which every later lookup of it may read; the lookup's
        own credential follows only when that listing fails. Public
        github.com already starts anonymously, and GHES, GHE Cloud, Azure
        DevOps and SSH list in their own state. A typed refusal (a cross-host
        move, a non-git endpoint) is raised as is.
        """
        from ..utils.git_credential_origin import GitCredentialOriginError

        cached = self._memoized_listing(dep_ref, attempt, peek=True)
        if cached is not None:
            return cached
        if attempt == (None, None) or not self._lists_credential_free_first(dep_ref):
            return self._memoized_listing(dep_ref, attempt)
        try:
            return self._memoized_listing(dep_ref, (None, None))
        except (GitCredentialOriginError, NotAGitEndpointError):
            raise
        except Exception:
            return self._memoized_listing(dep_ref, attempt)

    def _lists_credential_free_first(self, dep_ref: DependencyReference) -> bool:
        host = self._host
        if initial_transport_scheme(dep_ref, host._protocol_pref) == "ssh":
            return False
        kind = host.auth_resolver.classify_host(
            dep_ref.host or default_host(), port=dep_ref.port, host_type=dep_ref.host_type
        ).kind
        return kind in ("gitlab", "generic")

    def _resolve_shallow(self, dep_ref, ref, temp_dir):
        """Resolve a short name (or the default branch) with a shallow ``clone --branch``."""
        from ..utils.git_env import git_current_branch

        host = self._host
        clone_kwargs = {"depth": 1}
        if ref:
            clone_kwargs["branch"] = ref
        host._clone_with_fallback(
            dep_ref.repo_url, temp_dir, progress_reporter=None, dep_ref=dep_ref, **clone_kwargs
        )
        resolved_commit = _require_cloned_commit(host, temp_dir, dep_ref)
        ref_name = ref if ref else git_current_branch(temp_dir, env=host.git_env)
        return GitReferenceType.BRANCH, resolved_commit, ref_name

    def _resolve_in_clone(self, temp_dir, ref, dep_ref):
        """Resolve *ref* in a full clone; a fully qualified name only in its own namespace."""
        from ..utils.git_env import git_exact_ref_commit

        if ref.startswith("refs/heads/"):
            candidates = ((GitReferenceType.BRANCH, f"refs/remotes/origin/{ref[11:]}"),)
        elif ref.startswith("refs/tags/"):
            candidates = ((GitReferenceType.TAG, ref),)
        else:
            candidates = (
                (GitReferenceType.BRANCH, f"refs/remotes/origin/{ref}"),
                (GitReferenceType.TAG, f"refs/tags/{ref}"),
            )
        for ref_type, name in candidates:
            commit = git_exact_ref_commit(temp_dir, name, env=self._host.git_env)
            if commit:
                return ref_type, commit
        raise ValueError(
            f"Reference '{ref}' not found in repository {dep_ref.repo_url}."
            f"{self._case_variant_note(temp_dir, ref)}"
        )

    def _case_variant_note(self, temp_dir, ref: str) -> str:
        """Name the clone's branches and tags that match *ref* only in case (#6015)."""
        from ..cache.commit_reachability import case_variant_note
        from ..utils.git_env import run_git_text

        listed = run_git_text(
            [
                get_git_executable(),
                *("-C", str(temp_dir), "for-each-ref", "--format=%(refname)"),
                *("refs/remotes/origin/", "refs/tags/"),
            ],
            capture_output=True,
            env=self._host.git_env,
            stdin=subprocess.DEVNULL,
        )
        if listed.returncode != 0:
            return ""
        prefix = "refs/remotes/origin/"
        names = [
            f"refs/heads/{name[len(prefix) :]}" if name.startswith(prefix) else name
            for name in (listed.stdout or "").split()
            if name != f"{prefix}HEAD"
        ]
        return case_variant_note(names, ref)
