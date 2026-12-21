"""Git remote-URL identity parsing for org-policy discovery.

Split out of ``discovery.py`` (which grew past the file-length ratchet): the
canonical splitter :func:`_remote_url_parts` and the host-specific
:func:`_parse_remote_url` live here. ``discovery.py`` re-exports both and reads
the project's remote via its own ``_git_remote_origin_url``; the architecture
guard ``install-deployment-policy-remote-origin-owner`` keeps these the single
owners of git-remote reading and URL parsing.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from ..cache.url_normalize import SCP_LIKE_RE
from ..core.invocation_memo import forget_epoch
from ..utils.diagnostics import printable_ascii_text
from ..utils.git_env import get_git_executable, redact_git_diagnostic
from ..utils.github_host import (
    is_azure_devops_hostname,
    is_gitlab_hostname,
    is_visualstudio_legacy_hostname,
    parse_ado_repo_url,
)


class _Unset:
    """Sentinel type: an argument was not provided (distinct from ``None``)."""


_UNSET = _Unset()


class AmbiguousGitRemoteError(ValueError):
    """Several git remotes and none named ``origin`` (req-pl-012)."""

    def __init__(self, candidates: list[str]) -> None:
        self.candidates = candidates
        super().__init__(
            "cannot choose the project's git remote for org policy discovery: no 'origin' "
            f"and several remotes ({', '.join(candidates)}). Add an 'origin' remote or "
            "remove the extra remotes."
        )


class GitRemoteUnreadableError(RuntimeError):
    """Git could not report the project's remote: it timed out, refused the
    repository (for example dubious ownership) or is not installed.

    Distinct from "no remote": discovery reports ``remote_unreadable``, never
    ``no_git_remote``, so a project whose remote exists is not treated as
    remote-less.
    """


# One wall-clock budget for the up to three git reads of one remote lookup:
# never more than the three 5-second reads it replaces.
REMOTE_READ_DEADLINE_SECONDS = 15.0
_DUBIOUS_REPOSITORY_RE = re.compile(r"dubious ownership in repository at '(.*)'$", re.MULTILINE)


# Paths a printed Windows command may embed: inert inside double quotes in
# cmd, PowerShell and Git Bash alike.
_WINDOWS_COMMAND_PATH_RE = re.compile(r"[A-Za-z0-9 _./:\\-]+")


def command_path_argument(path: str, *, windows: bool | None = None) -> str | None:
    """*path* quoted for a command printed as a remedy, or ``None``.

    ``None`` means no quoting keeps *path* literal in the user's shell; the
    caller then names the step without printing a command. POSIX shells take
    any printable ASCII path through ``shlex.quote``; on Windows only paths of
    letters, digits, space and ``_ . / : \\ -`` are printed, double-quoted.
    """
    if os.name == "nt" if windows is None else windows:
        return f'"{path}"' if _WINDOWS_COMMAND_PATH_RE.fullmatch(path) else None
    return shlex.quote(path) if printable_ascii_text(path) == path else None


def _c_locale_env() -> dict[str, str]:
    """The process env with git's messages untranslated, so stderr classifies."""
    env = {k: v for k, v in os.environ.items() if k != "LANGUAGE"}
    env["LC_ALL"] = "C"
    return env


def _git(project_root: Path, *args: str, deadline: float) -> str | None:
    """Run ``git *args``: its output, ``None`` when git reports no such remote
    or no repository, or :class:`GitRemoteUnreadableError` on any other failure.
    """
    command = " ".join(("git", *args))
    remaining = deadline - time.monotonic()
    try:
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, 0)
        result = subprocess.run(
            [get_git_executable(), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=project_root,
            timeout=remaining,
            env=_c_locale_env(),
        )
    except subprocess.TimeoutExpired:
        raise GitRemoteUnreadableError(
            f"'{command}' did not finish within {REMOTE_READ_DEADLINE_SECONDS:g}s. "
            "Retry once the repository responds, or check it with 'git remote -v'"
        ) from None
    except OSError as exc:
        raise GitRemoteUnreadableError(
            f"could not run git ({exc.strerror or type(exc).__name__}). "
            "Install git or put it on PATH"
        ) from None
    if result.returncode == 0:
        return result.stdout.strip()
    stderr = result.stderr or ""
    # No such remote: rc 2, or rc 128 before git 2.30. rc 128 "not a git
    # repository": no work tree. Every other failure is an error.
    if result.returncode == 2 or "No such remote" in stderr or "not a git repository" in stderr:
        return None
    if "detected dubious ownership" in stderr:
        # git matches safe.directory against the path it printed (its realpath).
        named = _DUBIOUS_REPOSITORY_RE.search(stderr)
        repository = named.group(1) if named else str(project_root)
        refused = "git refused the repository: detected dubious ownership. If you trust it, "
        quoted = command_path_argument(repository)
        if quoted is None:
            raise GitRemoteUnreadableError(
                refused + "add this repository's path to git's safe.directory"
            )
        raise GitRemoteUnreadableError(
            f"{refused}run: git config --global --add safe.directory {quoted}"
        )
    detail = redact_git_diagnostic(stderr.strip().splitlines()[0] if stderr.strip() else "")
    raise GitRemoteUnreadableError(
        f"'{command}' exited {result.returncode}" + (f": {detail}" if detail else "")
    )


_READ_ORIGINS: dict[
    str, tuple[int, str | GitRemoteUnreadableError | None]
] = {}  # root -> (epoch, read)
_REUSING: list[bool] = []


@contextmanager
def reuse_remote_reads() -> Iterator[None]:
    """Answer from this process's earlier read of the same root.

    Only the verified-state record's writer enters this
    (install/verdict_record.py), right after the no-op it proved: the install
    never changes git remotes, and the record keys the git config bytes, so its
    git spawns add nothing.
    An answer read before user code ran (core/invocation_memo.forget_epoch)
    is never reused.
    """
    _REUSING.append(True)
    try:
        yield
    finally:
        _REUSING.pop()


def _git_remote_origin_url(project_root: Path) -> str | None:
    """Return the URL of the project's remote, or ``None`` when there is none.

    Canonical reader of the project's remote, shared by
    :func:`_extract_org_host_port_from_git_remote` and GitLab subgroup
    discovery so the ``git remote`` subprocesses live in one place.
    req-pl-012 (#4279): ``origin`` when present, else the single remote.

    Raises:
        AmbiguousGitRemoteError: no ``origin`` and several other remotes.
        GitRemoteUnreadableError: git could not report the remote; an error
            reading ``origin`` never falls through to the remote listing.
    """
    key, epoch = str(project_root), forget_epoch()
    read = _READ_ORIGINS.get(key)
    if _REUSING and read is not None and read[0] == epoch:
        if isinstance(read[1], GitRemoteUnreadableError):
            raise read[1]
        return read[1]
    deadline = time.monotonic() + REMOTE_READ_DEADLINE_SECONDS
    try:
        origin = _git(project_root, "remote", "get-url", "origin", deadline=deadline)
        if origin is None:
            listing = _git(project_root, "remote", deadline=deadline) or ""
            names = sorted(n for n in listing.splitlines() if n)
            if len(names) > 1:
                raise AmbiguousGitRemoteError(names)
            origin = (
                _git(project_root, "remote", "get-url", names[0], deadline=deadline)
                if names
                else None
            )
    except GitRemoteUnreadableError as exc:
        _READ_ORIGINS[key] = (epoch, exc)
        raise
    _READ_ORIGINS[key] = (epoch, origin)
    return origin


def _extract_org_host_port_from_git_remote(
    project_root: Path,
    *,
    remote_url: str | None | _Unset = _UNSET,
) -> tuple[str, str, int | None] | None:
    """Extract ``(org, host, port)`` from git remote origin.

    ``remote_url`` lets a caller that already read ``origin`` (e.g.
    ``discovery._auto_discover``) pass it in so the ``git remote get-url``
    subprocess runs exactly once per discovery. When left unset the origin is
    read here; an explicit ``None`` means "no remote" and is not re-read.
    """
    if isinstance(remote_url, _Unset):
        try:
            remote_url = _git_remote_origin_url(project_root)
        except (AmbiguousGitRemoteError, GitRemoteUnreadableError):
            # No single identity; auto-discovery reports either and routes it.
            return None
    if not remote_url:
        return None
    try:
        parsed_identity = _parse_remote_url(remote_url)
    except ValueError:
        return None
    if parsed_identity is None:
        return None
    port = None
    if "://" in remote_url:
        try:
            port = urlparse(remote_url).port
        except ValueError:
            return None
    return parsed_identity[0], parsed_identity[1], port


def remote_identity(project_root: Path) -> tuple[str, str, int | None] | None:
    """``(org, host, port)`` of the project's remote, ``None`` when it has none.

    Unlike :func:`_extract_org_host_port_from_git_remote`, a remote git could not
    read raises :class:`GitRemoteUnreadableError`, so a caller never mistakes it
    for "no remote".
    """
    try:
        remote_url = _git_remote_origin_url(project_root)
    except AmbiguousGitRemoteError:
        return None
    return _extract_org_host_port_from_git_remote(project_root, remote_url=remote_url)


def github_policy_origin(host: str, port: int | None) -> str:
    """``host`` or ``host:port``: the origin a GitHub-family policy is fetched from (#7236).

    Only a GitHub Enterprise Server host keeps a non-default port; github.com and
    ``*.ghe.com`` serve their API on another host, where the remote's port means nothing.
    """
    from ..core.host_providers import url_authority

    name = host.lower()
    if port in (None, 443) or name == "github.com" or name.endswith(".ghe.com"):
        return url_authority(host) if ":" in host else host  # IPv6 stays bracketed
    return url_authority(host, port)


def remote_https_port(remote_url: str | None, port: int | None) -> int | None:
    """*port* when *remote_url* is an https:// remote, else ``None``.

    Any other scheme's port (an SSH remote's) never names the HTTPS port policy
    is read on, for every host family (#7253).
    """
    if port is None or not remote_url:
        return None
    try:
        scheme = urlparse(remote_url).scheme.lower()
    except ValueError:
        return None
    return port if scheme == "https" else None


def github_policy_host(remote_url: str | None, host: str, port: int | None) -> str:
    """The policy origin for a remote on *host*: its port counts only for an https remote."""
    return github_policy_origin(host, remote_https_port(remote_url, port))


def project_https_port(project_root: Path, host: str) -> int | None:
    """:func:`remote_https_port` of the project's remote when it is on *host*."""
    try:
        remote_url = _git_remote_origin_url(project_root)
    except (AmbiguousGitRemoteError, GitRemoteUnreadableError):
        return None
    identity = _extract_org_host_port_from_git_remote(project_root, remote_url=remote_url)
    if identity is None or identity[1].lower() != host.lower():
        return None
    return remote_https_port(remote_url, identity[2])


def remote_policy_origin(project_root: Path, host: str, port: int | None) -> str:
    """:func:`github_policy_host` for the project's own remote (unreadable: *host*)."""
    if port is None:
        return host  # no port to keep: skip the remote read
    try:
        remote_url = _git_remote_origin_url(project_root)
    except (AmbiguousGitRemoteError, GitRemoteUnreadableError):
        return host
    return github_policy_host(remote_url, host, port)


def github_policy_refs(org: str, origin: str, candidates: Sequence[str]) -> list[str]:
    """The fetch and cache ref of each GitHub-family org policy candidate on *origin*."""
    prefix = f"{origin}/" if origin and origin != "github.com" else ""
    return [f"{prefix}{org}/{repo}" for repo in candidates]


def github_policy_repo(repo_ref: str) -> tuple[str, int | None, str, str] | None:
    """Split ``[host[:port]/]owner/repo`` into ``(host, port, owner, repo)``.

    ``None`` when *repo_ref* has fewer than two segments or a malformed port.
    """
    parts = repo_ref.split("/")
    if len(parts) == 2:
        return "github.com", None, parts[0], parts[1]
    if len(parts) < 3:
        return None
    try:
        origin = urlparse(f"//{parts[0]}")
        port = origin.port
    except ValueError:
        return None
    if not origin.hostname or port == 0:
        return None
    return origin.hostname, port, parts[1], "/".join(parts[2:])


def _extends_ref_origin(ref: str) -> tuple[str, int | None] | None:
    """``(host, port)`` an ``extends:`` ref names in its first segment, else ``None``.

    GitHub-family ``host[:port]/owner/repo`` and Azure DevOps
    ``host[:port]/org/project/repo`` share the authority form.
    """
    try:
        origin = urlparse(f"//{ref.split('/', 1)[0]}")
        port = origin.port
    except ValueError:
        return None
    if not origin.hostname or port == 0:
        return None
    return origin.hostname, port


def ado_parent_override(
    parent_ref: str, resolved: tuple[str, str, str, str], leaf_host: str, leaf_port: int | None
) -> str | None:
    """The ``https://`` URL an Azure DevOps ``extends:`` parent is read as, else ``None``.

    A parent naming another origin (another port) of the leaf's host is read exactly
    as its URL form ``https://host[:port]/org/project/_git/repo`` is (#7236); one on
    the leaf's origin, and a shorthand parent, are read through the leaf's backend.
    """
    from ..core.host_providers import url_authority
    from .discovery import _extract_extends_host

    org, project, repo, host = resolved
    if _extract_extends_host(parent_ref) is None or host.lower() != leaf_host.lower():
        return None
    origin = _extends_ref_origin(parent_ref)
    port = None if origin is None or origin[1] in (None, 443) else origin[1]
    if port == (None if leaf_port in (None, 443) else leaf_port):
        return None
    return f"https://{url_authority(host, port)}/{org}/{project}/_git/{repo}"


def extends_origin_crossed(leaf_host: str, leaf_port: int | None, ref: str) -> str | None:
    """The refusal for a GitHub-family ``host[:port]/owner/repo`` extends ref naming the
    leaf's host on another port (#7236), else ``None``; the host pin judges other hosts.
    An Azure DevOps parent on another port is read as its URL form
    (:func:`ado_parent_override`)."""
    if is_azure_devops_hostname(leaf_host) or is_gitlab_hostname(leaf_host):
        return None
    if ref.startswith(("http://", "https://")) or ref.count("/") < 2:
        return None
    parsed = _extends_ref_origin(ref)
    if parsed is None or parsed[0] != leaf_host.lower():
        return None
    named = github_policy_origin(parsed[0], parsed[1])
    leaf = github_policy_origin(leaf_host.lower(), leaf_port)
    if named == leaf:
        return None
    return (
        f"Policy extends: cross-origin reference rejected (leaf origin: {leaf}, extends "
        f"origin: {named}); a policy chain stays on one host and port"
    )


def _extract_org_from_git_remote(
    project_root: Path,
) -> tuple[str, str] | None:
    """Extract (org, host) from git remote origin URL.

    Handles:
    - https://github.com/contoso/my-project.git -> ("contoso", "github.com")
    - git@github.com:contoso/my-project.git -> ("contoso", "github.com")
    - https://github.example.com/contoso/my-project.git -> ("contoso", "github.example.com")
    """
    identity = _extract_org_host_port_from_git_remote(project_root)
    return (identity[0], identity[1]) if identity is not None else None


def _remote_url_parts(url: str) -> tuple[str, list[str]] | None:
    """Split a git remote URL into ``(host, path_segments)``.

    Canonical splitter shared by :func:`_parse_remote_url` (which applies
    host-specific org interpretation on top) and GitLab subgroup discovery
    (:func:`discovery._gitlab_namespace_descending`). Handles SCP-like SSH URLs
    with any username (not just ``git@``) and ``scheme://`` URLs. Path segments
    are cleaned of empty parts and the trailing ``.git`` suffix; no host-specific
    interpretation (ADO ``v3/`` prefix, visualstudio subdomain, ...) is applied
    here -- that stays the caller's responsibility.

    Returns ``None`` when the URL cannot be split.
    """
    if not url:
        return None

    # SCP-like SSH: <user>@<host>:<path> -- any user, not just `git`.
    # Closes #1159 for non-`git` SSH users (EMU, custom GHE accounts).
    scp_match = SCP_LIKE_RE.match(url)
    if scp_match:
        host = scp_match.group("host")
        path_part = scp_match.group("path")
        segments = [p for p in path_part.rstrip("/").removesuffix(".git").split("/") if p]
        if not host or not segments:
            return None
        return (host, segments)

    # HTTPS: https://github.com/owner/repo.git
    if "://" in url:
        try:
            parsed = urlparse(url)
        except Exception:
            # Deliberately broad: the legacy parser swallowed ANY exception
            # from ``urlparse`` here (cross-version defensiveness), and
            # ``test_https_url_parse_exception_returns_none`` pins that
            # contract. The ``/tfs/`` ValueError comes from
            # ``parse_ado_repo_url`` (in ``_parse_remote_url``), never from
            # ``urlparse`` here, so there is nothing to re-raise.
            return None
        host = parsed.hostname or ""
        segments = [
            p for p in parsed.path.strip("/").removesuffix(".git").rstrip("/").split("/") if p
        ]
        if not host or not segments:
            return None
        return (host, segments)

    return None


def _parse_remote_url(url: str) -> tuple[str, str] | None:
    """Parse a git remote URL into (org, host).

    Accepts SCP-style SSH URLs with any username (not just ``git@``), so
    EMU/GHE deployments that use a non-``git`` SSH user
    (e.g. ``enterprise-user@ghe.corp.com:org/repo.git``) parse correctly.
    Also handles Azure DevOps SSH URLs which carry an extra ``v3/``
    path prefix (``git@ssh.dev.azure.com:v3/<org>/<project>/<repo>``).

    Returns None if URL can't be parsed.
    """
    parts = _remote_url_parts(url)
    if parts is None:
        return None
    host, segments = parts

    # SCP-like SSH: <user>@<host>:<path> -- any user, not just `git`.
    if SCP_LIKE_RE.match(url):
        # Azure DevOps SSH carries a leading 'v3/' segment that is
        # NOT the org. The org is the second segment.
        if host == "ssh.dev.azure.com" and segments[0] == "v3" and len(segments) >= 2:
            return (segments[1], host)
        return (segments[0], host)

    # HTTPS: https://github.com/owner/repo.git
    # ADO:   https://dev.azure.com/org/project/_git/repo
    try:
        if is_azure_devops_hostname(host):
            ado_coordinates = parse_ado_repo_url(url)
            if ado_coordinates is None:
                return None
            return ado_coordinates[0], host
        if is_visualstudio_legacy_hostname(host):
            return (host[: -len(".visualstudio.com")], host)
        return (segments[0], host)
    except ValueError as exc:
        if "mounted below '/tfs/'" in str(exc):
            raise
        return None
    except Exception:
        return None
