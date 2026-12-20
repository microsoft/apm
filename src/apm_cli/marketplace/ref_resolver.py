"""Concurrent git ls-remote driver with in-memory ref cache.

``RefResolver`` runs ``git ls-remote`` against GitHub remotes, parses
the output, and caches results in memory (TTL 5 minutes) so that
multiple package entries pointing at the same remote only trigger a
single subprocess call.

Security notes
--------------
* Managed credentials use process-scoped Authorization headers and stay out of
  remote URLs. URL sanitization remains as defense for explicit userinfo.
* The ``translate_git_stderr`` helper from ``git_stderr.py`` is used
  to classify failures and produce actionable hints.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.auth_chain import AdoAuthChainExhaustedError
from ..core.auth_outcome import AuthAttemptFailed
from ..deps.git_remote_ops import tag_commit_shas
from ..utils.git_askpass_scope import askpass_scope
from ..utils.git_env import redact_git_diagnostic, run_git_text
from ..utils.github_host import (
    build_ado_https_clone_url,
    build_ado_ssh_url,
    build_https_clone_url,
    build_ssh_url,
    default_host,
    is_azure_devops_hostname,
    is_visualstudio_legacy_hostname,
)
from ._git_utils import redact_token as _redact_token  # noqa: F401
from .errors import GitLsRemoteError, OfflineMissError
from .git_stderr import translate_git_stderr

if TYPE_CHECKING:
    from .yml_schema import PackageEntry

__all__ = [
    "RefCache",
    "RefResolver",
    "RemoteRef",
    "explicit_ref_error",
    "is_commit_pin_ref",
    "package_entry_coordinates",
]

# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def is_commit_pin_ref(ref: str | None) -> bool:
    """Return whether a marketplace entry ``ref`` is a full commit-SHA pin.

    Shared by ``apm pack`` and ``apm marketplace check`` so both agree on
    which refs name a commit rather than a tag or branch.
    """
    return bool(ref and _SHA_RE.match(ref))


# Local import below avoids a dependency-model import cycle at module load time.
def _ado_coordinates_from_owner_repo(
    *,
    host: str,
    owner_repo: str,
) -> tuple[str, str, str]:
    """Return validated ADO coordinates from the canonical dependency owner."""
    from apm_cli.models.dependency.reference import DependencyReference

    try:
        return DependencyReference.canonical_ado_coordinates(host, owner_repo)
    except ValueError as exc:
        if "/_git/" in owner_repo:
            try:
                from ..core.host_providers import url_authority

                dep_ref = DependencyReference.parse(f"https://{url_authority(host)}/{owner_repo}")
                return DependencyReference.canonical_ado_coordinates(
                    dep_ref.host,
                    dep_ref.repo_url,
                )
            except ValueError:
                pass
        raise GitLsRemoteError(
            package=owner_repo,
            summary="Azure DevOps resolution requires org/project/repo coordinates.",
            hint=(
                "Re-add the dependency with the original Azure DevOps URL "
                "to regenerate the lock entry."
            ),
        ) from exc


def _ado_remote_path_for_coordinates(
    host: str,
    organization: str,
    project: str,
    repo: str,
) -> str:
    """Return the canonical HTTPS path for ADO coordinates."""
    quoted_project = urllib.parse.quote(project, safe="")
    quoted_repo = urllib.parse.quote(repo, safe="")
    if is_visualstudio_legacy_hostname(host):
        return f"/{quoted_project}/_git/{quoted_repo}"
    quoted_org = urllib.parse.quote(organization, safe="")
    return f"/{quoted_org}/{quoted_project}/_git/{quoted_repo}"


@dataclass(frozen=True)
class RemoteRef:
    """A single ref returned by ``git ls-remote``."""

    name: str  # e.g. "refs/tags/v1.2.0" or "refs/heads/main"
    sha: str  # 40-char hex SHA
    peeled_sha: str | None = None  # commit behind an annotated tag, when advertised


class _RemoteAttemptError(AuthAttemptFailed):
    """Carry one failed ls-remote result through AuthResolver fallback."""

    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        super().__init__(
            redact_git_diagnostic(result.stderr or f"git ls-remote exited {result.returncode}"),
            result=result,
        )


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_DEFAULT_TTL_SECONDS = 300.0  # 5 minutes


@dataclass
class _CacheEntry:
    refs: list[RemoteRef]
    timestamp: float


class RefCache:
    """In-memory cache keyed on the effective remote identity.

    TTL defaults to 5 minutes.  Not thread-safe on its own; callers
    should use external synchronisation (``RefResolver`` does this via
    a per-remote lock).
    """

    def __init__(self, ttl_seconds: float = _DEFAULT_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._store: dict[str, _CacheEntry] = {}

    def get(self, owner_repo: str) -> list[RemoteRef] | None:
        """Return cached refs or ``None`` on miss / expiry."""
        entry = self._store.get(owner_repo)
        if entry is None:
            return None
        if (time.monotonic() - entry.timestamp) > self._ttl:
            del self._store[owner_repo]
            return None
        return list(entry.refs)

    def put(self, owner_repo: str, refs: list[RemoteRef]) -> None:
        """Store *refs* for *owner_repo*."""
        self._store[owner_repo] = _CacheEntry(
            refs=list(refs),
            timestamp=time.monotonic(),
        )

    def clear(self) -> None:
        """Drop all entries."""
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def _parse_ls_remote_output(output: str) -> list[RemoteRef]:
    """Parse ``git ls-remote`` stdout into a list of ``RemoteRef``.

    Tags carry the commit a checkout of them lands on, as resolved by
    ``deps.git_remote_ops.tag_commit_shas``: an annotated or signed tag takes
    the SHA of its peeled record, which adds no ref of its own. Branches and
    other refs keep their only SHA. ``peeled_sha`` retains the same canonical
    commit for consumers that distinguish annotated tags from other refs.
    """
    records: list[tuple[str, str]] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        sha, refname = parts[0].strip(), parts[1].strip()
        if not _SHA_RE.match(sha):
            continue
        records.append((sha, refname))
    commits, annotated = tag_commit_shas(records)
    refs: list[RemoteRef] = []
    # Preserve record order; the owner's keys exclude peeled-only refnames.
    for sha, refname in records:
        if refname.startswith("refs/tags/"):
            if refname not in commits:
                continue  # the peeled record of an annotated tag
            sha = commits[refname]
        refs.append(
            RemoteRef(name=refname, sha=sha, peeled_sha=sha if refname in annotated else None)
        )
    return refs


class RefResolver:
    """Run ``git ls-remote`` and cache the results.

    Parameters
    ----------
    timeout_seconds:
        Per-call subprocess timeout.
    offline:
        When ``True``, only return cached refs; never call ``git``.
    stderr_translator_enabled:
        When ``True`` (default), stderr from failed ``git`` calls is
        classified via ``translate_git_stderr``.
    token:
        Optional PAT or bearer credential. Basic credentials are embedded in
        the URL; ADO bearer credentials are sent through ``http.extraheader``.
    auth_scheme:
        ``"basic"`` (default) or ``"bearer"`` from ``AuthContext``.
    transport_scheme:
        Primary transport selected by ``TransportSelector``. ``"ssh"`` uses
        the SSH URL builder and removes HTTP authorization channels; every
        other value preserves the existing HTTPS behavior.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        offline: bool = False,
        stderr_translator_enabled: bool = True,
        host: str | None = None,
        token: str | None = None,
        auth_scheme: str = "basic",
        git_env: dict[str, str] | None = None,
        auth_resolver=None,
        auth_target=None,
        transport_scheme: str = "https",
        ssh_user: str = "git",
        port: int | None = None,
        unauth_first: bool = False,
    ) -> None:
        self._timeout = timeout_seconds
        self._offline = offline
        self._stderr_translator = stderr_translator_enabled
        self._host: str = host or default_host() or "github.com"
        self._token: str | None = token
        self._auth_scheme = auth_scheme
        self._git_env = dict(git_env) if git_env is not None else None
        self._auth_resolver = auth_resolver
        self._auth_target = auth_target
        self._transport_scheme = transport_scheme
        self._ssh_user = ssh_user
        self._port = port
        self._unauth_first = unauth_first
        self._cache = RefCache()
        self._lock = threading.Lock()
        # Per-remote locks to serialise calls to the same remote while
        # allowing different remotes to proceed in parallel.
        self._remote_locks: dict[str, threading.Lock] = {}

    @property
    def cache(self) -> RefCache:
        """Expose cache for testing."""
        return self._cache

    def _remote_lock(self, owner_repo: str) -> threading.Lock:
        with self._lock:
            if owner_repo not in self._remote_locks:
                self._remote_locks[owner_repo] = threading.Lock()
            return self._remote_locks[owner_repo]

    def _git_url_and_env(
        self,
        owner_repo: str,
        *,
        remote_url: str | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Build the remote URL and auth environment for one git operation."""
        use_ssh = self._transport_scheme == "ssh"
        requested_bearer = self._auth_scheme == "bearer"
        ado_host = is_azure_devops_hostname(self._host)
        if requested_bearer and not ado_host:
            raise GitLsRemoteError(
                package="",
                summary=f"Bearer authentication is not supported for host '{self._host}'.",
                hint="Use bearer authentication only with an Azure DevOps host.",
            )
        if use_ssh:
            if ado_host:
                org, project, repo = _ado_coordinates_from_owner_repo(
                    host=self._host,
                    owner_repo=owner_repo,
                )
                ssh_host = "ssh.dev.azure.com" if self._host == "dev.azure.com" else self._host
                canonical_ssh_url = build_ado_ssh_url(org, project, repo, host=ssh_host)
            else:
                canonical_ssh_url = build_ssh_url(
                    self._host,
                    owner_repo,
                    port=self._port,
                    user=self._ssh_user,
                )
            if remote_url is not None:
                accepted_requested_urls = {
                    canonical_ssh_url,
                    canonical_ssh_url.removesuffix(".git"),
                }
                if remote_url not in accepted_requested_urls:
                    raise GitLsRemoteError(
                        package=owner_repo,
                        summary=(
                            "The canonical SSH remote URL does not match the configured "
                            "host or dependency coordinates."
                        ),
                        hint=(
                            "Re-add the dependency with its original URL to regenerate "
                            "the lock entry."
                        ),
                    )
                url = remote_url
            else:
                url = canonical_ssh_url
        elif remote_url is not None:
            parsed_remote = urllib.parse.urlparse(remote_url)
            expected_ado_path = (
                _ado_remote_path_for_coordinates(
                    self._host,
                    *_ado_coordinates_from_owner_repo(host=self._host, owner_repo=owner_repo),
                )
                if ado_host
                else None
            )
            expected_path = (
                expected_ado_path if ado_host else f"/{owner_repo.removesuffix('.git').strip('/')}"
            )
            expected_path = expected_path.removesuffix(".git").rstrip("/")
            actual_path = parsed_remote.path.removesuffix(".git").rstrip("/")
            # urlparse lowercases hostname per RFC 3986 3.2.2; normalize both sides.
            if (
                parsed_remote.scheme != "https"
                or parsed_remote.hostname != self._host.lower()
                or parsed_remote.port != self._port
                or actual_path != expected_path
                or parsed_remote.username is not None
                or parsed_remote.password is not None
                or parsed_remote.query
                or parsed_remote.fragment
            ):
                raise GitLsRemoteError(
                    package=owner_repo,
                    summary=(
                        "The canonical remote URL does not match the configured host "
                        "or dependency coordinates."
                    ),
                    hint=(
                        "Re-add the dependency with its original URL to regenerate the lock entry."
                    ),
                )
            # ADO HTTPS intentionally keeps credentials out of the URL; auth
            # is injected below through git http.extraheader.
            url = remote_url
        elif ado_host:
            org, project, repo = _ado_coordinates_from_owner_repo(
                host=self._host,
                owner_repo=owner_repo,
            )
            url = build_ado_https_clone_url(
                org,
                project,
                repo,
                host=self._host,
                port=self._port,
            )
        else:
            url = build_https_clone_url(
                self._host,
                owner_repo,
                port=self._port,
            )
        from apm_cli.core.auth import AuthResolver
        from apm_cli.core.ssh_origins import is_ssh_origin

        if self._git_env is not None:
            env = dict(self._git_env)
        else:
            host_kind = "ado" if ado_host else "github"
            env = AuthResolver._build_git_env(
                self._token,
                scheme=self._auth_scheme,
                host_kind=host_kind,
            )
        if ado_host and self._token and not use_ssh:
            env = AuthResolver._build_git_env(
                self._token,
                scheme=self._auth_scheme,
                host_kind="ado",
                base_env=env,
            )
        if not use_ssh and is_ssh_origin(url):
            # An HTTPS listing on an ssh:// port carries nothing configured (#7253).
            from apm_cli.core.auth_chain import anonymous_git_env

            env = anonymous_git_env(AuthResolver(), None)
        if use_ssh:
            from ..utils.git_env import clear_git_auth_env

            clear_git_auth_env(env)
            env.pop("GIT_ASKPASS", None)
        from ..utils.git_env import set_non_answering_prompts

        if not use_ssh:
            set_non_answering_prompts(env)
        else:
            env["GIT_TERMINAL_PROMPT"] = "0"
        return url, env

    def list_remote_refs(
        self,
        owner_repo: str,
        *,
        remote_url: str | None = None,
    ) -> list[RemoteRef]:
        """Fetch all tags and heads from the configured Git host.

        Results are cached; subsequent calls for the same remote return
        the cached value until the TTL expires.

        Parameters
        ----------
        owner_repo:
            ``"owner/repo"`` string (no host, no ``.git`` suffix).
        remote_url:
            Canonical requested URL that Git must receive for an exact
            ``insteadOf`` rewrite, or the canonical ADO HTTPS URL. Pass
            consistently for the same logical remote within one
            ``RefResolver`` lifetime so cache identity stays aligned.

        Returns
        -------
        list[RemoteRef]
            Parsed refs (tags + heads).

        Raises
        ------
        OfflineMissError
            In offline mode when the cache has no entry.
        GitLsRemoteError
            When the ``git ls-remote`` subprocess fails.
        """
        cache_key = remote_url or owner_repo
        lock = self._remote_lock(cache_key)
        with lock:
            # Check cache first
            cached = self._cache.get(cache_key)
            if cached is not None:
                return cached

            if self._offline:
                raise OfflineMissError(package="", remote=cache_key)

            url, env = self._git_url_and_env(owner_repo, remote_url=remote_url)

            def _run_remote(run_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
                from ..utils.git_env import git_remote_refs

                return git_remote_refs(
                    url,
                    timeout=self._timeout,
                    env=run_env,
                    options=("--tags", "--heads"),
                )

            try:
                if self._unauth_first and self._auth_resolver is not None:

                    def _attempt(
                        _token: str | None,
                        attempt_env: dict[str, str],
                    ) -> subprocess.CompletedProcess[str]:
                        attempt = _run_remote(attempt_env)
                        if attempt.returncode != 0:
                            raise _RemoteAttemptError(attempt)
                        return attempt

                    try:
                        result = self._auth_resolver.try_with_fallback(
                            self._host,
                            _attempt,
                            org=owner_repo.partition("/")[0],
                            port=self._port,
                            path=owner_repo,
                            unauth_first=True,
                            base_env=self._git_env,
                        )
                    except _RemoteAttemptError as exc:
                        result = exc.result
                elif self._ado_chain_eligible():
                    org, _project, _repo = _ado_coordinates_from_owner_repo(
                        host=self._host,
                        owner_repo=owner_repo,
                    )

                    def _ado_attempt(
                        _token: str | None,
                        attempt_env: dict[str, str],
                    ) -> subprocess.CompletedProcess[str]:
                        # auth-delegated: try_with_fallback walks PAT -> az
                        # bearer -> path-scoped helper and classifies failures.
                        attempt = _run_remote(attempt_env)
                        if attempt.returncode != 0:
                            raise _RemoteAttemptError(attempt)
                        return attempt

                    try:
                        result = self._auth_resolver.try_with_fallback(
                            self._host,
                            _ado_attempt,
                            org=org,
                            port=self._port,
                            path=owner_repo,
                            remote_url=url,
                            base_env=self._git_env,
                        )
                    except _RemoteAttemptError as exc:
                        result = exc.result
                    except AdoAuthChainExhaustedError as exc:
                        raise GitLsRemoteError(
                            package="",
                            summary=str(exc),
                            hint=(
                                "Set ADO_APM_PAT, run 'az login', or store a repository "
                                "credential in Git Credential Manager."
                            ),
                        ) from exc
                else:
                    result = _run_remote(env)
            except subprocess.TimeoutExpired:
                raise GitLsRemoteError(  # noqa: B904
                    package="",
                    summary=f"git ls-remote timed out after {self._timeout}s for '{owner_repo}'.",
                    hint="Increase --timeout or check your network connection.",
                )
            except OSError as exc:
                raise GitLsRemoteError(  # noqa: B904
                    package="",
                    summary=f"Failed to run git ls-remote for '{owner_repo}'.",
                    hint=f"Ensure git is installed and on PATH. Error: {exc}",
                )

            if result.returncode != 0:
                stderr = redact_git_diagnostic(result.stderr)
                if self._stderr_translator:
                    translated = translate_git_stderr(
                        stderr,
                        exit_code=result.returncode,
                        operation="ls-remote",
                        remote=owner_repo,
                    )
                    raise GitLsRemoteError(
                        package="",
                        summary=translated.summary,
                        hint=translated.hint,
                    )
                raise GitLsRemoteError(
                    package="",
                    summary=f"git ls-remote failed for '{owner_repo}' (exit {result.returncode}).",
                    hint=redact_git_diagnostic(stderr[:200]) if stderr else "No stderr output.",
                )

            refs = _parse_ls_remote_output(result.stdout)
            self._cache.put(cache_key, refs)
            return refs

    def _ado_chain_eligible(self) -> bool:
        """Return whether ls-remote must run under the AuthResolver ADO chain."""
        return (
            self._auth_resolver is not None
            and is_azure_devops_hostname(self._host)
            and self._transport_scheme != "ssh"
        )

    # -----------------------------------------------------------------
    # Single-ref resolution (no cache)
    # -----------------------------------------------------------------

    def resolve_ref_sha(self, owner_repo: str, ref: str = "HEAD") -> str:
        """Resolve a single ref to its concrete SHA via ``git ls-remote``.

        Unlike ``list_remote_refs`` this queries a single ref and does
        not cache the result (the caller typically stores the SHA
        immediately).

        Parameters
        ----------
        owner_repo:
            ``"owner/repo"`` string (no host, no ``.git`` suffix).
        ref:
            The ref to resolve (default ``"HEAD"``).

        Returns
        -------
        str
            40-char hex SHA.

        Raises
        ------
        GitLsRemoteError
            When the ref does not exist or the subprocess fails.
        """
        url, env = self._git_url_and_env(owner_repo)
        try:
            from ..utils.git_env import git_remote_refs

            result = git_remote_refs(
                url,
                ref,
                timeout=self._timeout,
                env=env,
            )
        except subprocess.TimeoutExpired:
            raise GitLsRemoteError(  # noqa: B904
                package="",
                summary=f"git ls-remote timed out after {self._timeout}s for '{owner_repo}'.",
                hint="Increase --timeout or check your network connection.",
            )
        except OSError as exc:
            raise GitLsRemoteError(  # noqa: B904
                package="",
                summary=f"Failed to run git ls-remote for '{owner_repo}'.",
                hint=f"Ensure git is installed and on PATH. Error: {exc}",
            )

        if result.returncode != 0:
            stderr = redact_git_diagnostic(result.stderr)
            if self._stderr_translator:
                translated = translate_git_stderr(
                    stderr,
                    exit_code=result.returncode,
                    operation="ls-remote",
                    remote=owner_repo,
                )
                raise GitLsRemoteError(
                    package="",
                    summary=translated.summary,
                    hint=translated.hint,
                )
            raise GitLsRemoteError(
                package="",
                summary=f"git ls-remote failed for '{owner_repo}' (exit {result.returncode}).",
                hint=redact_git_diagnostic(stderr[:200]) if stderr else "No stderr output.",
            )

        refs = _parse_ls_remote_output(result.stdout)
        if not refs:
            raise GitLsRemoteError(
                package="",
                summary=f"Ref '{ref}' not found on remote '{owner_repo}'.",
                hint="Check that the ref exists and you have access to the repository.",
            )
        return refs[0].sha

    # -----------------------------------------------------------------
    # Commit reachability (no cache)
    # -----------------------------------------------------------------

    @askpass_scope()  # the probe's own askpass folder goes with it, on every path (#6499)
    def commit_exists(self, owner_repo: str, sha: str) -> bool:
        """Return whether the remote serves commit *sha* to a fetch.

        ``git ls-remote`` only advertises ref tips, so a commit-SHA pin
        that is not a tip is verified by a shallow, tree-less fetch of
        that exact commit into a throwaway bare repository. The server
        decides which commits it serves; a commit it refuses is treated
        as unreachable.

        Raises
        ------
        ValueError
            When *sha* is not a full 40-character lowercase commit SHA.
        OfflineMissError
            In offline mode; reachability needs the network.
        GitLsRemoteError
            When git cannot run or the fetch times out.
        """
        if not is_commit_pin_ref(sha):
            raise ValueError(f"not a full commit SHA: {sha!r}")
        if self._offline:
            raise OfflineMissError(package="", remote=owner_repo)

        from ..config import get_apm_temp_dir
        from ..utils.git_credential_origin import refusal_in, run_moved_once
        from ..utils.git_env import (
            get_git_executable,
            git_network_env,
            git_no_templates_args,
            git_subprocess_env,
            offline_git_env,
        )
        from ..utils.path_security import safe_rmtree

        url, env = self._git_url_and_env(owner_repo)
        git_exe = get_git_executable()
        timeout = max(self._timeout, 30.0)
        tmpdir = Path(tempfile.mkdtemp(prefix="apm-commit-probe-", dir=get_apm_temp_dir()))
        try:
            bare = tmpdir / "probe.git"
            subprocess.run(
                [git_exe, "init", *git_no_templates_args(), "--bare", str(bare)],
                check=True,
                capture_output=True,
                env=git_subprocess_env(env),
                stdin=subprocess.DEVNULL,
                timeout=timeout,
            )

            def _fetch(remote_url: str):
                return run_git_text(
                    [
                        git_exe,
                        "--git-dir",
                        str(bare),
                        "fetch",
                        "--no-tags",
                        "--depth=1",
                        "--filter=tree:0",
                        remote_url,
                        sha,
                    ],
                    capture_output=True,
                    env=git_network_env(remote_url, env, git_dir=bare),
                    stdin=subprocess.DEVNULL,
                    timeout=timeout,
                )

            # A credentialed move on the same host is fetched once at its new URL.
            fetch = run_moved_once(
                _fetch, url, lambda moved: git_network_env(moved, env, git_dir=bare)
            )
            if fetch.returncode != 0:
                refusal = refusal_in(str(fetch.stderr or ""))
                if refusal is not None:  # a move to another host, not an unavailable commit
                    raise GitLsRemoteError(package="", summary=refusal, hint="")
                return False
            verify = run_git_text(
                [
                    git_exe,
                    "--git-dir",
                    str(bare),
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    sha + "^{commit}",
                ],
                capture_output=True,
                env=offline_git_env(env),  # reads the probe bare only, never a lazy fetch
                stdin=subprocess.DEVNULL,
                timeout=timeout,
            )
            return verify.returncode == 0 and verify.stdout.strip() == sha
        except subprocess.TimeoutExpired:
            raise GitLsRemoteError(  # noqa: B904
                package="",
                summary=f"git fetch timed out after {timeout}s for '{owner_repo}'.",
                hint="Check your network connection and retry.",
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise GitLsRemoteError(  # noqa: B904
                package="",
                summary=f"Failed to run git fetch for '{owner_repo}'.",
                hint=f"Ensure git is installed and on PATH. Error: {exc}",
            )
        finally:
            with contextlib.suppress(Exception):
                safe_rmtree(tmpdir, tmpdir.parent)

    def close(self) -> None:
        """Release resources (cache, locks)."""
        self._cache.clear()
        with self._lock:
            self._remote_locks.clear()


def package_entry_coordinates(
    entry: PackageEntry, source_base: str | None
) -> tuple[str | None, str, str | None, str | None]:
    """Return ``(host, owner_repo, org, display_url)`` for *entry*, mirroring the build-time
    routing in ``MarketplaceBuilder._remote_source_coordinates`` so that
    ``check``, ``package set`` and ``pack`` resolve every entry against the
    same host AND the same per-org auth hint.

    - Full HTTPS entries retain their encoded display URL while
      ``DependencyReference`` supplies decoded repository and ADO coordinates.
    - A host-prefixed shorthand (``host.tld/owner/repo``) is an override with
      no org hint, matching the builder.
    - Otherwise, when ``marketplace.sourceBase`` is set, a host-less source
      composes onto the base. ``DependencyReference`` supplies its decoded
      identity and ADO org hint, while a non-ADO sourceBase keeps its decoded
      leading path segment as the per-org hint.
    - Otherwise the source stays a default-host ``owner/repo`` with no hint.
    """
    from ..models.dependency.host_virtual import repository_owner
    from ..models.dependency.reference import DependencyReference

    if entry.host:
        if entry.source_url is not None:
            dependency = DependencyReference.parse(entry.source_url)
            return (
                dependency.host,
                dependency.repo_url,
                dependency.ado_organization,
                entry.source_url,
            )
        return entry.host, entry.source, None, None
    if source_base:
        source_url = f"{source_base}/{entry.source}"
        dependency = DependencyReference.parse(source_url)
        org = dependency.ado_organization or repository_owner(dependency.repo_url)
        return dependency.host, dependency.repo_url, org, source_url
    return None, entry.source, None, None


_HEX_REF_RE = re.compile(r"[0-9a-fA-F]{7,64}")


def explicit_ref_error(
    ref: str,
    refs: list[RemoteRef],
    *,
    resolver: RefResolver,
    owner_repo: str,
    offline: bool,
) -> str:
    """Return an error for an explicit ``ref``, or ``""`` when it resolves.

    Shared by ``apm marketplace check`` and ``apm marketplace package
    add/set`` so authoring never stores a ref that check would reject.

    Tag and branch names match first, as before. A full commit SHA that no
    name matches is accepted when it is a branch tip or when the
    remote serves that commit; ``ls-remote`` alone never lists it.
    """
    for r in refs:
        short = r.name
        if short.startswith("refs/tags/"):
            short = short[len("refs/tags/") :]
        elif short.startswith("refs/heads/"):
            short = short[len("refs/heads/") :]
        if ref in (short, r.name):
            return ""
    if is_commit_pin_ref(ref):
        # Only a branch tip is necessarily a commit; a tag may name a tree or blob.
        if any(r.name.startswith("refs/heads/") and r.sha == ref for r in refs):
            return ""
        if offline:
            return f"Commit '{ref}' cannot be verified offline"
        if resolver.commit_exists(owner_repo, ref):
            return ""
        return f"Commit '{ref}' not reachable on remote"
    if _HEX_REF_RE.fullmatch(ref):
        return f"Ref '{ref}' not found; commit pins need the full 40-char lowercase SHA"
    return f"Ref '{ref}' not found"
