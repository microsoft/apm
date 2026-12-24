"""Utilities for handling GitHub, GitHub Enterprise, Azure DevOps, and Artifactory hostnames and URLs."""

import functools
import os
import re
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from apm_cli.core.remediation import GITHUB_GITLAB_HOST_CONFLICT

_ADO_SERVER_BASE_PATH_ERROR = (
    "Azure DevOps Server URLs mounted below '/tfs/' are not currently "
    "supported. Use a root-hosted collection URL such as "
    "'https://server/DefaultCollection/project/_git/repo'."
)


GITHUB_HOST_BARE_HINT = (
    "GITHUB_HOST takes a host name such as ghe.example.com, optionally with "
    ":port; a leading https:// and a trailing slash or dot are ignored; a "
    "path, query, credentials or another scheme are not supported."
)

# Host shapes v0.39.2 resolved: DNS labels (also single-label and
# underscore names) and IPv4 literals.
_CONFIGURED_HOST = re.compile(
    r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?)*"
)


_T = TypeVar("_T")


class InvalidGitHubHostError(ValueError):
    """``GITHUB_HOST`` names no usable host; never silently replaced by github.com."""


def configured_github_host() -> str:
    """Return ``GITHUB_HOST`` normalised, or ``""`` when unset (#5585).

    The single reader of ``GITHUB_HOST``. Whitespace, an ``http(s)://``
    scheme, one trailing slash and a trailing dot are stripped and the host
    is lowercased; a ``:port`` is kept as written, so a host:port value
    resolves as it did before. A path, query, fragment, credentials, another
    scheme or an empty or out-of-range port raises
    :class:`InvalidGitHubHostError`; the message never repeats the raw value.
    """
    raw = os.environ.get("GITHUB_HOST", "").strip()
    if not raw:
        return ""
    value = raw
    if "://" in value:
        scheme, _, value = value.partition("://")
        if scheme.lower() not in {"http", "https"}:
            raise InvalidGitHubHostError(GITHUB_HOST_BARE_HINT)
    if value.endswith("/"):
        value = value[:-1]
    host, colon, port = value.partition(":")
    host = host.lower().rstrip(".")
    if colon and not (port.isdigit() and 0 < int(port) < 65536):
        raise InvalidGitHubHostError(GITHUB_HOST_BARE_HINT)
    if len(host) > 253 or not _CONFIGURED_HOST.fullmatch(host):
        raise InvalidGitHubHostError(GITHUB_HOST_BARE_HINT)
    return f"{host}:{port}" if colon else host


def exit_on_unusable_github_host() -> None:
    """Refuse with a named ``[x]`` and exit 1 when ``GITHUB_HOST`` is unusable.

    Install calls this before its first write (the lifecycle locks), so a
    command refused on ``GITHUB_HOST`` leaves home and project untouched.
    """
    try:
        configured_github_host()
    except InvalidGitHubHostError as error:
        from apm_cli.utils.console import _rich_error

        _rich_error(str(error), symbol="error")
        raise SystemExit(1) from None


def refuse_unusable_github_host(run: Callable[..., _T]) -> Callable[..., _T]:
    """Run :func:`exit_on_unusable_github_host` before *run* (and its lifecycle lock)."""

    @functools.wraps(run)
    def wrapped(*args: Any, **kwargs: Any) -> _T:
        exit_on_unusable_github_host()
        return run(*args, **kwargs)

    return wrapped


def strict_credential_host() -> str:
    """The one host strict mode lets GitHub-class environment tokens reach.

    ``GITHUB_HOST`` may carry a scheme (``https://ghe.example.com``) or a port;
    only its hostname counts, as in v0.39.2. Unset means ``github.com``.
    """
    try:
        return configured_github_host().partition(":")[0] or "github.com"
    except InvalidGitHubHostError:
        # Strict mode then lets GitHub-class tokens reach no configured host.
        return ""


def predicate_github_host() -> str:
    """The configured host for a yes/no host predicate; ``""`` when unusable.

    An unusable ``GITHUB_HOST`` makes every predicate answer "not GitHub", so
    no GitHub token is selected; commands refuse it earlier, before writing.
    """
    try:
        return configured_github_host()
    except InvalidGitHubHostError:
        return ""


def _get_ghes_host() -> str:
    """Return the normalised GITHUB_HOST env value (``""`` when unusable)."""
    return predicate_github_host()


def _get_gitlab_single_host() -> str:
    """Return the normalised GITLAB_HOST env value."""
    return os.environ.get("GITLAB_HOST", "").strip().lower().split("/")[0]


def _get_gitlab_hosts_list() -> list[str]:
    """Return normalised APM_GITLAB_HOSTS entries."""
    raw = os.environ.get("APM_GITLAB_HOSTS", "")
    return [part.strip().lower().split("/")[0] for part in raw.split(",") if part.strip()]


def _normalize_configured_host(value: str) -> str:
    """Return a lowercase hostname from one configured host value."""
    candidate = value.strip()
    if not candidate:
        return ""
    parsed = urllib.parse.urlsplit(
        candidate if "://" in candidate else f"//{candidate}",
        scheme="https",
    )
    try:
        if parsed.port is not None:
            return ""
    except ValueError:
        return ""
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username:
        return ""
    return (parsed.hostname or "").lower()


def _get_ado_single_host() -> str:
    """Return the normalized ADO_HOST env value."""
    return _normalize_configured_host(os.environ.get("ADO_HOST", ""))


def _get_ado_hosts_list() -> list[str]:
    """Return normalized APM_ADO_HOSTS entries."""
    raw = os.environ.get("APM_ADO_HOSTS", "")
    return [host for part in raw.split(",") if (host := _normalize_configured_host(part))]


def _is_valid_ado_server_fqdn(hostname: str) -> bool:
    """Return whether an ADO Server setting is a DNS name, not an IP literal."""
    return is_valid_fqdn(hostname) and not all(label.isdigit() for label in hostname.split("."))


def default_host() -> str:
    """Return the default Git host: the normalised ``GITHUB_HOST``, else github.com.

    Raises :class:`InvalidGitHubHostError` for an unusable ``GITHUB_HOST``;
    callers must not swallow it into a github.com default.
    """
    return configured_github_host() or "github.com"


# ``default_host:`` of the manifest whose dependency entries are being read or
# written. Set only through :func:`manifest_default_host_scope`, which callers
# enter via ``apm_cli.models.dependency.manifest_host.manifest_host_scope_for``.
_MANIFEST_DEFAULT_HOST: ContextVar[str | None] = ContextVar(
    "apm_manifest_default_host", default=None
)


def shorthand_default_host() -> str:
    """Return the host that shorthand ``owner/repo`` dependencies resolve to.

    Precedence: the ``default_host:`` of the manifest being read (only inside
    :func:`manifest_default_host_scope`) > ``GITHUB_HOST`` > ``github.com``.
    ``apm_cli.models.dependency.manifest_host`` owns how shorthand is parsed
    and written under it (OpenAPM req-mf-009 / req-mf-019). Auth and
    transport decisions keep using :func:`default_host`.
    """
    return _MANIFEST_DEFAULT_HOST.get() or default_host()


def validate_manifest_default_host(value: object) -> str | None:
    """Validate an apm.yml ``default_host:`` value; return it lowercased.

    ``None`` means the field is absent. Anything other than a bare hostname
    (no scheme, port, path, or credentials) raises ``ValueError``.
    """
    if value is None:
        return None
    if isinstance(value, str) and is_valid_fqdn(value) and "/" not in value:
        return value.lower()
    raise ValueError(
        f"Invalid 'default_host' in apm.yml: expected a bare hostname such as "
        f"'gitlab.com' (no scheme, port, or path), got {value!r}"
    )


@contextmanager
def manifest_default_host_scope(host: str | None) -> Iterator[None]:
    """Resolve shorthand dependencies against a manifest's ``default_host``.

    *host* must already be validated by :func:`validate_manifest_default_host`.
    ``None`` restores the implementation default (``GITHUB_HOST`` or
    ``github.com``) so a nested manifest without the field never inherits its
    parent's value.
    """
    token = _MANIFEST_DEFAULT_HOST.set(host)
    try:
        yield
    finally:
        _MANIFEST_DEFAULT_HOST.reset(token)


def is_azure_devops_hostname(hostname: str | None) -> bool:
    """Return True if hostname is Azure DevOps (cloud or server).

    Accepts:
    - dev.azure.com (Azure DevOps Services)
    - ssh.dev.azure.com (Azure DevOps Services SSH)
    - *.visualstudio.com (legacy Azure DevOps URLs)
    - ADO_HOST -- single on-prem Azure DevOps Server hostname
    - APM_ADO_HOSTS -- comma-separated list of on-prem Azure DevOps Server hostnames

    To configure an on-prem Azure DevOps Server, set ADO_HOST (or APM_ADO_HOSTS
    for multiple servers):

      export ADO_HOST=ado.corp.example.com
      export APM_ADO_HOSTS=ado1.corp.example.com,ado2.corp.example.com

    Note: GITHUB_HOST does NOT configure ADO Server hostnames; use ADO_HOST.
    """
    if not hostname:
        return False
    h = _normalize_configured_host(hostname)
    if not h:
        return False
    if h == "dev.azure.com":
        return True
    if h == "ssh.dev.azure.com":
        return True
    if h.endswith(".visualstudio.com"):
        return True
    ado_single = _get_ado_single_host()
    if ado_single and ado_single == h and _is_valid_ado_server_fqdn(h):
        return True
    return any(
        entry and entry == h and _is_valid_ado_server_fqdn(entry) for entry in _get_ado_hosts_list()
    )


def is_azure_devops_services_hostname(hostname: str | None) -> bool:
    """Return True for Azure DevOps Services hosts only, never a configured Server.

    ``dev.azure.com``, ``ssh.dev.azure.com`` and ``*.visualstudio.com``; an
    on-prem Azure DevOps Server named by ``ADO_HOST`` / ``APM_ADO_HOSTS`` is not.
    """
    if not hostname:
        return False
    h = _normalize_configured_host(hostname)
    return bool(h) and (
        h in ("dev.azure.com", "ssh.dev.azure.com") or h.endswith(".visualstudio.com")
    )


def is_visualstudio_legacy_hostname(hostname: str | None) -> bool:
    """Return True if hostname is a legacy ``*.visualstudio.com`` ADO host.

    For these hosts the Azure DevOps organisation is encoded in the subdomain
    (e.g. ``myorg.visualstudio.com``) rather than as the first path segment.
    This is in contrast to ``dev.azure.com`` where the org is the first path
    segment (``dev.azure.com/org/project/repo``).
    """
    if not hostname:
        return False
    return hostname.lower().endswith(".visualstudio.com")


def reject_unsupported_ado_server_base_path(dependency_str: str) -> None:
    """Reject ADO Server URLs mounted below an unsupported path prefix."""
    source = dependency_str.split("#", 1)[0].strip()
    if source.lower().startswith(("ssh://", "git@")):
        return
    if source.lower().startswith(("https://", "http://")):
        parsed = urllib.parse.urlsplit(source)
        host = parsed.hostname or ""
        segments = [segment for segment in parsed.path.split("/") if segment]
    else:
        parts = [segment for segment in source.split("/") if segment]
        if len(parts) < 2:
            return
        try:
            host = urllib.parse.urlsplit(f"//{parts[0]}").hostname or ""
        except ValueError:
            return
        segments = parts[1:]
    if (
        not is_azure_devops_hostname(host)
        or host in {"dev.azure.com", "ssh.dev.azure.com"}
        or is_visualstudio_legacy_hostname(host)
        or "_git" not in segments
    ):
        return
    git_index = segments.index("_git")
    if segments[0].lower() == "tfs" and git_index >= 3:
        raise ValueError(_ADO_SERVER_BASE_PATH_ERROR)


def is_gitlab_hostname(hostname: str | None) -> bool:
    """Return True if *hostname* is GitLab SaaS or a GitLab host from env configuration.

    Matches, in order of what this function checks (not full ``classify_host`` order):

    - ``gitlab.com`` (case-insensitive)
    - ``GITLAB_HOST`` -- single self-managed host (same pattern as ``GITHUB_HOST`` for GHES)
    - ``APM_GITLAB_HOSTS`` -- comma-separated list of self-managed hosts

    **GHES precedence:** If ``GITHUB_HOST`` matches *hostname* under the same
    rules as ``AuthResolver.classify_host`` (GHES, not ``gitlab.com`` SaaS),
    this returns ``False`` so GitLab env lists cannot claim an enterprise
    GitHub host.
    """
    if not hostname:
        return False
    h = hostname.strip().lower().split("/")[0]

    # GHES precedence: GITHUB_HOST match is enterprise GitHub, not GitLab, even if
    # the same host appears in GitLab env vars (GHES takes priority over any
    # GitLab environment hint).
    ghes_host = _get_ghes_host()
    if (
        ghes_host
        and ghes_host == h
        and ghes_host not in {"github.com", "gitlab.com"}
        and not ghes_host.endswith(".ghe.com")
        and is_valid_fqdn(ghes_host)
    ):
        return False

    if h == "gitlab.com":
        return True
    gitlab_single = _get_gitlab_single_host()
    if gitlab_single and gitlab_single == h:
        return is_valid_fqdn(h)
    return any(entry and entry == h and is_valid_fqdn(entry) for entry in _get_gitlab_hosts_list())


def has_github_gitlab_host_env_conflict(hostname: str | None) -> bool:
    """Return True when *hostname* is claimed as GHES via ``GITHUB_HOST`` and also as GitLab.

    Uses the same GHES-env match rules as :func:`is_gitlab_hostname` (GHES precedence
    block): ``GITHUB_HOST`` must be a valid FQDN, not ``github.com`` / ``gitlab.com``,
    and not ``*.ghe.com``. If that host is also ``GITLAB_HOST`` or listed in
    ``APM_GITLAB_HOSTS``, bare FQDN shorthand cannot be disambiguated without user action.

    This does **not** change GitLab vs GHES classification elsewhere.
    """
    if not hostname:
        return False
    h = hostname.strip().lower().split("/")[0]
    if not is_valid_fqdn(h):
        return False

    ghes_host = _get_ghes_host()
    github_claims_as_ghes = (
        ghes_host
        and ghes_host == h
        and ghes_host not in {"github.com", "gitlab.com"}
        and not ghes_host.endswith(".ghe.com")
        and is_valid_fqdn(ghes_host)
    )
    if not github_claims_as_ghes:
        return False

    gitlab_single = _get_gitlab_single_host()
    if gitlab_single and gitlab_single == h and is_valid_fqdn(h):
        return True

    return any(entry and entry == h and is_valid_fqdn(entry) for entry in _get_gitlab_hosts_list())


def format_github_gitlab_host_conflict_error(hostname: str) -> str:
    """Human-readable error when :func:`has_github_gitlab_host_env_conflict` is True."""
    return (
        f"Host '{hostname}' is configured as both GitHub Enterprise via GITHUB_HOST "
        f"and GitLab via GITLAB_HOST or APM_GITLAB_HOSTS. "
        f"APM cannot safely infer whether this shorthand is a nested repository path "
        f"or a repository plus package path.\n\n"
        "Use object form in apm.yml:\n"
        f"  - git: https://{hostname}/owner/repo\n"
        "    path: path/inside/repo\n\n"
        f"Or {GITHUB_GITLAB_HOST_CONFLICT.bind(host=hostname).clause()}:\n"
        f"  env -u GITHUB_HOST GITLAB_HOST={hostname} apm install <package>"
    )


def maybe_raise_bare_fqdn_github_gitlab_conflict(raw: str) -> None:
    """Raise ``ValueError`` for ambiguous bare FQDN shorthand when GHES/GitLab envs conflict.

    Explicit ``https://``, ``http://``, ``ssh://``, ``git@``, and protocol-relative URLs
    are excluded. Only applies when there are at least three path segments after the host
    (same threshold as GitLab direct shorthand probing).
    """
    from apm_cli.models.dependency.host_virtual import (
        reject_bare_fqdn_github_gitlab_conflict,
    )

    reject_bare_fqdn_github_gitlab_conflict(raw)


def is_github_hostname(hostname: str | None) -> bool:
    """Return True if hostname should be treated as GitHub (cloud or enterprise).

    Accepts ``github.com``, hosts that end with ``.ghe.com``, and any custom
    GitHub Enterprise Server host configured via the ``GITHUB_HOST`` env var.

    The ``GITHUB_HOST`` check mirrors the GHES detection in
    :meth:`~apm_cli.core.auth.AuthResolver.classify_host` so that parse-time
    host classification (used by ``_detect_virtual_package`` and
    ``_resolve_shorthand_to_parsed_url``) agrees with install-time auth
    routing.  Without this, FQDN shorthand with subpaths (e.g.
    ``ghe.example.com/org/repo/packages/skill``) embeds the subpath into the
    git URL instead of splitting into ``git:`` + ``path:``.
    """
    if not hostname:
        return False
    h = hostname.lower()
    if h == "github.com":
        return True
    if h.endswith(".ghe.com"):
        return True
    # GHES: GITHUB_HOST env var points to a custom GitHub Enterprise Server.
    # Use the same normalization as AuthResolver.classify_host() (.lower()
    # only, no .split("/")[0]) so both stages agree on which env values match.
    ghes_host = predicate_github_host()
    return bool(
        ghes_host
        and ghes_host == h
        and ghes_host not in {"github.com", "gitlab.com"}
        and not ghes_host.endswith(".ghe.com")
        and not is_azure_devops_hostname(ghes_host)
        and is_valid_fqdn(ghes_host)
    )


def is_supported_git_host(hostname: str | None) -> bool:
    """Return True if hostname is a supported Git hosting platform.

    Supports:
    - GitHub.com
    - GitHub Enterprise (*.ghe.com)
    - Azure DevOps Services (dev.azure.com)
    - Azure DevOps legacy (*.visualstudio.com)
    - Any FQDN set via GITHUB_HOST environment variable
    - Any valid FQDN (generic git host support for GitLab, Bitbucket, etc.)
    """
    if not hostname:
        return False

    # Check GitHub hosts
    if is_github_hostname(hostname):
        return True

    # Check Azure DevOps hosts
    if is_azure_devops_hostname(hostname):
        return True

    # Accept the configured default host (supports custom Azure DevOps Server, etc.)
    configured_host = predicate_github_host()
    if configured_host and hostname.lower() == configured_host:
        return True

    # Accept any valid FQDN as a generic git host (GitLab, Bitbucket, self-hosted, etc.)
    return bool(is_valid_fqdn(hostname))


def unsupported_host_error(hostname: str, context: str | None = None) -> str:
    """Generate an actionable error message for unsupported Git hosts.

    Args:
        hostname: The hostname that was rejected
        context: Optional context message (e.g., "Protocol-relative URLs are not supported")

    Returns:
        str: A user-friendly error message with fix instructions
    """
    try:
        current_host = configured_github_host()
    except InvalidGitHubHostError:
        current_host = "<not a usable host>"

    msg = ""
    if context:
        msg += f"{context}\n\n"

    msg += f"Invalid Git host: '{hostname}'.\n"
    msg += "\n"
    msg += "APM supports any valid FQDN as a Git host, including:\n"
    msg += "  * github.com\n"
    msg += "  * *.ghe.com (GitHub Enterprise Cloud)\n"
    msg += "  * dev.azure.com, *.visualstudio.com (Azure DevOps)\n"
    msg += "  * gitlab.com, bitbucket.org, or any self-hosted Git server\n"
    msg += "\n"

    if current_host:
        msg += f"Your GITHUB_HOST is set to: '{current_host}'\n"
        msg += f"But you're trying to use: '{hostname}'\n"
        msg += "\n"

    msg += f"To use '{hostname}', set the appropriate environment variable:\n"
    msg += "\n"
    msg += "  For GitHub Enterprise Server:\n"
    msg += "  # Linux/macOS:\n"
    msg += f"  export GITHUB_HOST={hostname}\n"
    msg += "\n"
    msg += "  # Windows (PowerShell):\n"
    msg += f'  $env:GITHUB_HOST = "{hostname}"\n'
    msg += "\n"
    msg += "  # Windows (Command Prompt):\n"
    msg += f"  set GITHUB_HOST={hostname}\n"
    msg += "\n"
    msg += "  For on-prem Azure DevOps Server:\n"
    msg += "  # Linux/macOS:\n"
    msg += f"  export ADO_HOST={hostname}\n"
    msg += "\n"
    msg += "  # Windows (PowerShell):\n"
    msg += f'  $env:ADO_HOST = "{hostname}"\n'
    msg += "\n"
    msg += "  # Windows (Command Prompt):\n"
    msg += f"  set ADO_HOST={hostname}\n"

    return msg


def build_raw_content_url(owner: str, repo: str, ref: str, file_path: str) -> str:
    """Build a raw.githubusercontent.com URL for fetching file content.

    This CDN endpoint is not subject to the GitHub REST API rate limit and
    does not require authentication for public repositories.

    Only valid for github.com -- GitHub Enterprise Server and GHE Cloud Data
    Residency hosts do not have a ``raw.githubusercontent.com`` equivalent.

    Args:
        owner: Repository owner (user or organisation)
        repo: Repository name
        ref: Git reference (branch, tag, or commit SHA)
        file_path: Path to file within the repository

    Returns:
        str: ``https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{file_path}``
    """
    encoded_ref = urllib.parse.quote(ref, safe="")
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{encoded_ref}/{file_path}"


_SSH_USER_RE = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_.+-]*$")
_SSH_USER_MAX_LEN = 64


def validate_ssh_user(user: str) -> str:
    """Validate an SSH username; return it unchanged or raise ``ValueError``.

    Allowlist policy (deliberately strict):

    - First character must be alphanumeric or underscore. This blocks
      SSH option injection vectors like ``-oProxyCommand=...`` from ever
      reaching ``git clone`` argv as a userinfo segment.
    - Remaining characters are letters, digits, ``.``, ``+``, ``-``, ``_``.
      This forbids ``/`` (path escape), ``@`` (double-userinfo confusion
      in ``ssh://user@host``), ``:`` (port confusion), and any whitespace
      or control character (log/ANSI injection).
    - Maximum length 64 bytes: long enough for any legitimate username
      and short enough to bound log size and reject buffer-abuse payloads.

    The shape matches the ``user`` group in ``SCP_LIKE_RE``
    (``cache/url_normalize.py``) so SCP-shorthand inputs that parsed
    successfully never fail this validation, while ``ssh://`` URLs (whose
    userinfo is percent-decoded by ``urllib.parse``) are still gated.
    """
    if not user:
        raise ValueError("SSH user must be a non-empty string")
    if len(user) > _SSH_USER_MAX_LEN:
        raise ValueError(f"SSH user is too long ({len(user)} > {_SSH_USER_MAX_LEN} chars)")
    if not _SSH_USER_RE.match(user):
        # Do NOT echo the raw user value -- a hostile apm.yml could embed
        # control characters that survive log emission. Show only the length.
        raise ValueError(
            f"Invalid SSH user (length {len(user)}). "
            "Allowed: alphanumerics, '.', '+', '-', '_'; "
            "must not start with '-'."
        )
    return user


def build_ssh_url(
    host: str,
    repo_ref: str,
    port: int | None = None,
    user: str = "git",
) -> str:
    """Build an SSH clone URL for the given host and repo_ref (owner/repo).

    When ``port`` is set, emit the explicit ``ssh://`` form because SCP
    shorthand (``git@host:path``) cannot carry a port -- the ``:`` is the path
    separator. Without a port, keep the compact SCP shorthand (no behavioural
    change for the common case).

    ``user`` defaults to ``"git"`` for backward compatibility with public
    GitHub / GitLab / Bitbucket which all expect that fixed account name.
    Non-default usernames (EMU SSH accounts, self-hosted servers with a
    different bot user) are passed through after ``validate_ssh_user``.
    """
    from apm_cli.core.host_providers import url_authority

    safe_user = validate_ssh_user(user)
    if port:
        return f"ssh://{safe_user}@{url_authority(host, port)}/{repo_ref}.git"
    return f"{safe_user}@{url_authority(host)}:{repo_ref}.git"


def build_https_clone_url(
    host: str,
    repo_ref: str,
    port: int | None = None,
) -> str:
    """Build a credential-free HTTPS clone URL.

    Credentials never travel in the URL; they are injected through git env
    (``http.extraheader`` / credential helpers) by :class:`AuthResolver`.

    ``port`` is embedded in the netloc (``host:port``) when set so custom
    HTTPS ports (e.g. self-hosted Git servers on 8443) are preserved.
    Returned Git-family URLs always carry the ``.git`` suffix, matching the
    SSH and plain-HTTP builders.
    """
    from apm_cli.core.host_providers import url_authority

    netloc = url_authority(host, port)
    # Keep the .git suffix: hosts like GitBucket serve smart-HTTP only at
    # the .git path (no redirect), while GitHub / GitLab / Bitbucket / Gitea
    # accept both. This also keeps parity with the SSH and plain-HTTP builders.
    return f"https://{netloc}/{repo_ref}.git"


# Azure DevOps URL builders


def build_ado_https_clone_url(
    org: str,
    project: str,
    repo: str,
    host: str = "dev.azure.com",
    port: int | None = None,
) -> str:
    """Build a credential-free Azure DevOps HTTPS clone URL.

    The standard format is: https://dev.azure.com/{org}/{project}/_git/{repo}
    PATs and bearer tokens are injected through git env by
    :class:`AuthResolver`, never embedded in the URL.

    Args:
        org: Azure DevOps organization name
        project: Azure DevOps project name
        repo: Repository name
        host: Azure DevOps host (default: dev.azure.com)
        port: Optional non-default HTTPS port for Azure DevOps Server

    Returns:
        str: HTTPS clone URL for Azure DevOps
    """
    from apm_cli.core.host_providers import url_authority

    quoted_project = urllib.parse.quote(project, safe="")
    netloc = url_authority(host, port)
    org_path = "" if is_visualstudio_legacy_hostname(host) else f"{org}/"
    return f"https://{netloc}/{org_path}{quoted_project}/_git/{repo}"


def build_authorization_header_git_env(scheme: str, credential: str) -> dict:
    """Build env vars to inject an HTTP Authorization header into git operations.

    Uses git's GIT_CONFIG_COUNT/KEY_N/VALUE_N mechanism to set
    ``http.extraheader`` via the environment, NOT via a ``-c`` command-line
    flag.  Command-line flags appear in the OS process table and may be
    captured by host-level monitoring; environment variables are private
    to the spawned process.

    The returned dict is intended to be merged into a base env (e.g.
    ``os.environ.copy()``) before being passed to ``Repo.clone_from(env=...)``
    or ``subprocess.run(..., env=...)``.

    Args:
        scheme: HTTP auth scheme, e.g. ``"Bearer"`` or ``"Basic"``.
        credential: The credential value (token or base64-encoded user:pass).

    Returns:
        dict: ``{GIT_CONFIG_COUNT, GIT_CONFIG_KEY_0, GIT_CONFIG_VALUE_0}``.

    Note:
        Callers MUST NOT log the returned dict.  ``GIT_CONFIG_VALUE_0``
        contains the credential.

    Warning:
        Do NOT dict-merge this overlay onto an env that may already carry
        indexed ``GIT_CONFIG_*`` entries -- the hardcoded count resets the
        set and clobbers index 0 (#2368).  Use
        :func:`set_authorization_header_git_env` for that case.
    """
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: {scheme} {credential}",
    }


def build_ado_bearer_git_env(bearer_token: str) -> dict:
    """Build env vars to authenticate to Azure DevOps with an Entra ID bearer.

    Azure DevOps accepts AAD bearer tokens anywhere a PAT is accepted.  AAD
    JWTs are typically 1.5-2.5KB which exceeds safe URL-embedding limits
    and would leak into git's own logs and the OS process table.  Header
    injection avoids both issues.

    Args:
        bearer_token: An AAD JWT scoped to the ADO resource GUID
            ``499b84ac-1321-427f-aa17-267ca6975798``.

    Returns:
        dict: env-var overlay for the spawned git subprocess.
    """
    return build_authorization_header_git_env("Bearer", bearer_token)


def set_authorization_header_git_env(env: dict[str, str], scheme: str, credential: str) -> None:
    """Delegate Git authorization replacement to the child-env owner."""
    from apm_cli.utils.git_env import set_git_authorization_header

    set_git_authorization_header(env, scheme, credential)


def set_ado_bearer_git_env(env: dict[str, str], bearer_token: str) -> None:
    """Set an ADO AAD bearer Authorization header on *env* in place.

    In-place variant of :func:`build_ado_bearer_git_env`; see
    :func:`set_authorization_header_git_env` for why rewriting (rather
    than dict-merging) the ``GIT_CONFIG_*`` set matters.
    """
    set_authorization_header_git_env(env, "Bearer", bearer_token)


# SSH-specific auth failure signals from OpenSSH stderr.
# Covers: missing key, agent has no identities, host key mismatch, and
# explicit server rejection ("no more authentication methods to try" is the
# final line OpenSSH emits after exhausting all auth methods).
# NOTE: connectivity errors ("could not resolve hostname", "connection refused")
# are intentionally NOT listed here -- those are transient network/firewall
# failures, not auth failures, and must defer to the real download phase.
_SSH_AUTH_FAILURE_SIGNALS = (
    "permission denied",
    "publickey",
    "no more authentication methods",
    "host key verification failed",
    "no supported authentication methods",
    "too many authentication failures",
    "agent refused operation",
)

# SSH connectivity failure signals -- network/firewall errors that are NOT
# auth failures.  The preflight probe defers these (continues) so the real
# download phase can surface them with full diagnostics.
_SSH_CONNECTIVITY_SIGNALS = (
    "could not resolve hostname",
    "connection refused",
    "network is unreachable",
    "connection timed out",
)


# Key failures: the SSH key remedy (load the key) applies (#7307 B5).
_SSH_KEY_FAILURE_SIGNALS = (
    "enter passphrase for key",
    "incorrect passphrase supplied",
    "bad passphrase",
    "read_passphrase",
    "permission denied (publickey)",
    # OpenSSH BatchMode=yes output when all keys are skipped (e.g. an
    # encrypted key with no ssh-agent loaded).
    "no supported authentication methods remain",
    "no more authentication methods to try",
)
# A strict SSH plan also reads a method list naming publickey anywhere, such as
# "(publickey,password)" or "(password,publickey)", as a key failure (#7448); with
# fallback allowed the message stays as it was.
_STRICT_SSH_KEY_FAILURE_RE = re.compile(r"permission denied \((?:[^)]*,)?publickey(?:,[^)]*)?\)")

# Other SSH failure causes, named in the failure message instead of the key remedy.
_HOST_KEY_UNTRUSTED = (
    "the host key for {host} is not trusted; verify it and add it to "
    "~/.ssh/known_hosts (for example with '{keyscan}', checked against "
    "the provider's published fingerprints)"
)
# A changed key: the old entry must go once the new key is verified, or it stays trusted.
_HOST_KEY_CHANGED = (
    "the host key for {host} changed; verify the new key against the provider's "
    "published fingerprints, then replace the old entry in ~/.ssh/known_hosts "
    "(for example with 'ssh-keygen -R {known_host}', then '{keyscan}')"
)
_SSH_FAILURE_CAUSES = (
    ("remote host identification has changed", _HOST_KEY_CHANGED),
    ("host key verification failed", _HOST_KEY_UNTRUSTED),
    ("connection refused", "connection refused"),
    ("timed out", "connection timed out"),
    ("could not resolve hostname", "host name not resolved"),
    ("network is unreachable", "network unreachable"),
    ("agent refused operation", "the SSH agent refused the operation"),
)


# OpenSSH's own authentication refusals. A bare "permission denied" can be a
# server's message after a successful key authentication; it is not one of them.
_OPENSSH_AUTH_REFUSALS = (
    "permission denied (",
    "no more authentication methods to try",
    "no supported authentication methods",
    "too many authentication failures",
    "agent refused operation",
)


def is_openssh_auth_refusal(text: str | None) -> bool:
    """Whether SSH *text* is OpenSSH refusing authentication (``Permission denied (...)``
    and its exhausted-methods forms), never a server's own permission message."""
    lowered = (text or "").lower()
    return any(signal in lowered for signal in _OPENSSH_AUTH_REFUSALS)


def is_ssh_key_failure_signal(text: str | None, *, strict: bool = False) -> bool:
    """Whether SSH *text* reports a key failure (passphrase or public key refused).

    *strict*: the plan was SSH only, so a method-list refusal counts too.
    """
    lowered = (text or "").lower()
    if any(marker in lowered for marker in _SSH_KEY_FAILURE_SIGNALS):
        return True
    return strict and _STRICT_SSH_KEY_FAILURE_RE.search(lowered) is not None


# A server's answer over SSH that the repository is missing or invisible: Git's,
# GitHub's, GitLab's and Azure DevOps' wording. No bare number is read as an HTTP
# status, so "known_hosts:404" stays a host-key failure (#7448).
_SSH_REPOSITORY_NOT_FOUND_RE = re.compile(
    r"repository not found|\brepository '[^'\n]*' not found|"
    r"project you were looking for could not be found|\bTF401019\b",
    re.IGNORECASE,
)


def is_ssh_repository_not_found(text: str | None) -> bool:
    """Whether an SSH failure *text* reports a missing (or invisible) repository.

    False when OpenSSH itself failed (a key, the host key, or the connection):
    the server never answered for the repository.
    """
    if not text or _SSH_REPOSITORY_NOT_FOUND_RE.search(text) is None:
        return False
    lowered = text.lower()
    openssh_failure = (
        "host key verification failed",
        "remote host identification has changed",
        *_SSH_CONNECTIVITY_SIGNALS,
    )
    return not is_openssh_auth_refusal(text) and not any(
        signal in lowered for signal in openssh_failure
    )


def is_ssh_connectivity_failure(text: str | None) -> bool:
    """Whether SSH *text* reports that no connection was made (refused, timed out,
    unresolved host, unreachable network)."""
    lowered = (text or "").lower()
    return "timed out" in lowered or any(s in lowered for s in _SSH_CONNECTIVITY_SIGNALS)


def ssh_host_for(host: str | None) -> str:
    """The SSH host a dependency on *host* connects to (Azure DevOps Services: ssh.dev.azure.com)."""
    name = (host or "").lower()
    if name in ("dev.azure.com", "ssh.dev.azure.com") or name.endswith(".visualstudio.com"):
        return "ssh.dev.azure.com"
    return host or ""


def ssh_failure_cause(text: str | None, ssh_host: str, port: int | None = None) -> str:
    """The cause (and step) an SSH failure *text* names when it is not a key failure.

    *port*: the SSH port attempted; known_hosts keys a nondefault one as ``[host]:port``.
    """
    lowered = (text or "").lower()
    from apm_cli.core.host_providers import known_hosts_entry

    nondefault = bool(port and port != 22)
    keyscan = f"ssh-keyscan -p {port} {ssh_host}" if nondefault else f"ssh-keyscan {ssh_host}"
    entry = known_hosts_entry(ssh_host, port)
    # A bracketed entry is quoted so a shell does not glob it.
    known_host = f'"{entry}"' if nondefault else entry
    for marker, cause in _SSH_FAILURE_CAUSES:
        if marker in lowered:
            return cause.format(host=ssh_host, keyscan=keyscan, known_host=known_host)
    return "the SSH connection failed"


def ssh_failure_names_cause(host: str | None, host_type: str | None = None) -> bool:
    """Whether a strict SSH failure on *host* that is not a key failure names its cause.

    GitHub, GitLab (a host setting or a dependency's ``type: gitlab``) and Azure
    DevOps, as the provider registry classifies them (#7307 B5, #7448); any other
    Git host keeps its generic message, host and port included (record v3, G5).
    """
    from apm_cli.core.host_providers import classify_host_provider

    return bool(host) and classify_host_provider(host, host_type=host_type).kind != "generic"


def ssh_connection_failure(host: str, text: str | None, port: int | None = None) -> str:
    """The one headline of an SSH failure that is not a key failure (#7307 B5)."""
    cause = ssh_failure_cause(text, ssh_host_for(host), port)
    return f"SSH connection for {host} failed: {cause}"


def is_ado_auth_failure_signal(text: str | BaseException | None) -> bool:
    """Return True if ``text`` classifies as an Azure DevOps auth failure.

    Thin compatibility wrapper over the canonical classifier
    :func:`apm_cli.core.auth_outcome.classify_auth_outcome`; call sites route
    through ``AuthResolver.try_with_fallback`` instead of calling this.
    """
    from apm_cli.core.auth_outcome import classify_auth_outcome

    if text is None or (isinstance(text, str) and not text.strip()):
        return False
    return classify_auth_outcome(
        host_kind="ado",
        error=text,
        credential_presented=True,
    ).is_auth_failure


def is_ssh_auth_failure_signal(text: str | None) -> bool:
    """Return True if ``text`` matches an SSH auth failure signal.

    Accepts raw stderr from ``subprocess.run`` (git ls-remote over SSH).
    Matches case-insensitively.

    Covers OpenSSH error messages for: missing or rejected public key,
    exhausted authentication methods, and host key mismatch.

    Does NOT match connectivity/network errors such as DNS resolution
    failures ("could not resolve hostname") or firewall blocks
    ("connection refused") -- those are transient network conditions, not
    auth failures, and must be left to the real download phase to surface.
    See ``_SSH_CONNECTIVITY_SIGNALS`` for the complementary set.
    """
    if not text:
        return False
    lowered = text.lower()
    return any(signal in lowered for signal in _SSH_AUTH_FAILURE_SIGNALS)


def build_ado_ssh_url(
    org: str,
    project: str,
    repo: str,
    host: str = "ssh.dev.azure.com",
    port: int | None = None,
) -> str:
    """Build the Azure DevOps SSH clone URL for *host*, cloud or server.

    Azure DevOps Services (``dev.azure.com``, ``ssh.dev.azure.com``,
    ``*.visualstudio.com``) is served over SSH by ``ssh.dev.azure.com``:
        git@ssh.dev.azure.com:v3/{org}/{project}/{repo}

    An Azure DevOps Server keeps its own host and port (#7288):
        ssh://git@{host}[:port]/{org}/{project}/_git/{repo}
    """
    quoted_project = urllib.parse.quote(project, safe="")
    name = (host or "ssh.dev.azure.com").lower()
    if name in {"dev.azure.com", "ssh.dev.azure.com"} or name.endswith(".visualstudio.com"):
        return f"git@ssh.dev.azure.com:v3/{org}/{quoted_project}/{repo}"
    from apm_cli.core.host_providers import url_authority

    netloc = url_authority(host, port)
    return f"ssh://git@{netloc}/{org}/{quoted_project}/_git/{repo}"


def build_ado_api_url(
    org: str,
    project: str,
    repo: str,
    path: str,
    ref: str = "main",
    host: str = "dev.azure.com",
    port: int | None = None,
) -> str:
    """Build Azure DevOps REST API URL for file contents.

    API format: https://dev.azure.com/{org}/{project}/_apis/git/repositories/{repo}/items

    Args:
        org: Azure DevOps organization name
        project: Azure DevOps project name
        repo: Repository name
        path: Path to file within the repository
        ref: Git reference (branch, tag, or commit). Defaults to "main"
        host: Azure DevOps host (default: dev.azure.com)
        port: Optional non-default HTTPS port for Azure DevOps Server

    Returns:
        str: API URL for retrieving file contents
    """
    api_host = "dev.azure.com" if host == "ssh.dev.azure.com" else host
    from apm_cli.core.host_providers import url_authority

    api_netloc = url_authority(api_host, port)
    encoded_path = urllib.parse.quote(path, safe="")
    quoted_org = urllib.parse.quote(org, safe="")
    quoted_project = urllib.parse.quote(project, safe="")
    quoted_repo = urllib.parse.quote(repo, safe="")
    quoted_ref = urllib.parse.quote(ref, safe="")
    org_path = "" if is_visualstudio_legacy_hostname(api_host) else f"{quoted_org}/"
    # A full commit is a commit version, never a branch of that name (#5583).
    is_commit = len(ref) in (40, 64) and re.fullmatch(r"[0-9a-fA-F]+", ref) is not None
    version_type = "&versionDescriptor.versionType=commit" if is_commit else ""
    return (
        f"https://{api_netloc}/{org_path}{quoted_project}/_apis/git/repositories/{quoted_repo}/items"
        f"?path={encoded_path}&versionDescriptor.version={quoted_ref}{version_type}&api-version=7.0"
    )


def parse_ado_repo_url(url: str | None) -> tuple[str, str, str] | None:
    """Decompose an Azure DevOps repo URL into ``(org, project, repo)``.

    Inverse of :func:`build_ado_https_clone_url` -- accepts the standard
    ``_git`` clone shape on both ADO hostnames:

    - ``https://dev.azure.com/{org}/{project}/_git/{repo}`` (org in path)
    - ``https://{org}.visualstudio.com/{project}/_git/{repo}`` (org in subdomain)

    A trailing ``.git`` and any segments after ``{repo}`` (virtual sub-paths)
    are ignored. Path segments are percent-decoded so an encoded project name
    (e.g. ``my%20project``) round-trips; callers that rebuild a URL (e.g.
    :func:`build_ado_api_url`) re-encode as needed.

    Returns ``None`` when *url* is not an ADO host or does not contain the
    ``_git`` marker, so callers can fall back to a generic code path rather
    than guessing at a malformed decomposition.
    """
    if not url:
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    hostname = parsed.hostname or ""
    if not is_azure_devops_hostname(hostname):
        return None

    path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    segments = [urllib.parse.unquote(s) for s in path.split("/") if s]
    if "_git" not in segments:
        return None
    git_idx = segments.index("_git")
    if (
        not is_visualstudio_legacy_hostname(hostname)
        and hostname not in {"dev.azure.com", "ssh.dev.azure.com"}
        and segments[0].lower() == "tfs"
        and git_idx >= 3
    ):
        raise ValueError(_ADO_SERVER_BASE_PATH_ERROR)
    # repo is the segment immediately after the ``_git`` marker.
    if git_idx + 1 >= len(segments):
        return None
    repo = segments[git_idx + 1]
    before = segments[:git_idx]

    if is_visualstudio_legacy_hostname(hostname):
        # Legacy ``*.visualstudio.com``: org lives in the subdomain, the path
        # before ``_git`` is just the project.
        org = hostname.split(".")[0]
        if len(before) < 1:
            return None
        project = before[-1]
    else:
        # ``dev.azure.com``: org and project both precede ``_git``.
        if len(before) < 2:
            return None
        org, project = before[0], before[1]

    if not (org and project and repo):
        return None
    return org, project, repo


def is_artifactory_path(path_segments: list) -> bool:
    """Return True if path segments indicate a JFrog Artifactory VCS repository.

    Artifactory VCS paths follow the pattern: artifactory/{repo-key}/{owner}/{repo}
    Detection: first segment is 'artifactory' and there are at least 4 segments.
    """
    return len(path_segments) >= 4 and path_segments[0].lower() == "artifactory"


def iter_artifactory_boundary_candidates(path_segments: list, shape_filter=None):
    """Yield ``(prefix, owner, repo, virtual_path)`` candidates shallow-first.

    Mirrors :meth:`DependencyReference.iter_gitlab_direct_shorthand_boundary_candidates`:
    enumerate every plausible (owner, repo) split and let the caller probe each
    one against the Artifactory proxy.  The probe (HEAD on the archive URL)
    decides the real boundary; this iterator only proposes candidates.

    If *shape_filter* is provided, candidates whose ``virtual_path`` fails the
    filter are skipped.  The candidate with no virtual path (``k == n``) is
    always yielded as the all-as-repo fallback so callers that need a
    deterministic answer (no probing) can pick it.

    The ``//`` empty-segment notation explicitly marks the repo / virtual
    boundary and short-circuits the iterator to a single candidate.

    Returns nothing for non-Artifactory paths.
    """
    if not is_artifactory_path(path_segments):
        return
    repo_key = path_segments[1]
    prefix = f"artifactory/{repo_key}"
    remaining = path_segments[2:]
    if not remaining:
        return
    owner = remaining[0]
    after_owner = remaining[1:]
    n = len(after_owner)
    if n == 0:
        return

    if "" in after_owner:
        empty_idx = after_owner.index("")
        repo_parts = after_owner[:empty_idx]
        suffix_parts = [s for s in after_owner[empty_idx + 1 :] if s]
        if repo_parts:
            yield (
                prefix,
                owner,
                "/".join(repo_parts),
                "/".join(suffix_parts) if suffix_parts else None,
            )
        return

    for k in range(1, n + 1):
        repo = "/".join(after_owner[:k])
        suffix_parts = after_owner[k:]
        suffix = "/".join(suffix_parts) if suffix_parts else None
        if suffix is not None and shape_filter is not None and not shape_filter(suffix):
            continue
        yield (prefix, owner, repo, suffix)


def parse_artifactory_path(path_segments: list) -> tuple:
    """Parse Artifactory path into ``(prefix, owner, repo, virtual_path)``.

    Parse-time output is intentionally simple and unambiguous: ``owner`` is the
    first segment after ``artifactory/{key}``, ``repo`` is the next segment,
    and any further segments become ``virtual_path``.  The authoritative
    boundary -- needed for nested GitLab subgroup paths behind the Artifactory
    proxy -- is determined by :func:`apm_cli.install.artifactory_resolver.\
_resolve_artifactory_boundary`, which probes archive URLs and rebuilds the
    dependency reference at the verified boundary.

    The ``//`` notation (empty segment) is honored as an explicit, deterministic
    boundary marker so users can opt out of probing.

    Returns None if not a valid Artifactory path.
    """
    if not is_artifactory_path(path_segments):
        return None
    repo_key = path_segments[1]
    prefix = f"artifactory/{repo_key}"
    remaining = path_segments[2:]
    if not remaining:
        return None
    owner = remaining[0]
    after_owner = remaining[1:]
    if not after_owner:
        return None

    if "" in after_owner:
        empty_idx = after_owner.index("")
        repo_parts = after_owner[:empty_idx]
        suffix_parts = [s for s in after_owner[empty_idx + 1 :] if s]
        if not repo_parts:
            # ``owner//virtual`` has no segments before the explicit boundary,
            # so there is no repo to install -- reject as invalid rather than
            # falling through and returning ``repo=''``.
            return None
        return (
            prefix,
            owner,
            "/".join(repo_parts),
            "/".join(suffix_parts) if suffix_parts else None,
        )

    repo = after_owner[0]
    virtual_path = "/".join(after_owner[1:]) if len(after_owner) > 1 else None
    return (prefix, owner, repo, virtual_path)


class ArchiveUrls(tuple):
    """Archive URLs in try order; the first ``literal_count`` keep the declared casing."""

    literal_count: int

    def __new__(cls, urls: tuple, literal_count: int) -> "ArchiveUrls":
        built = super().__new__(cls, urls)
        built.literal_count = literal_count
        return built


def build_artifactory_archive_url(
    host: str,
    prefix: str,
    owner: str,
    repo: str,
    ref: str = "main",
    scheme: str = "https",
    *,
    fold_case: bool = False,
) -> ArchiveUrls:
    """Build Artifactory VCS archive download URLs.

    Returns a tuple of URLs to try in order.  Because Artifactory proxies
    the upstream server's native URL scheme, we attempt GitHub-style,
    GitLab-style, and codeload.github.com-style archive paths so the caller
    does not need to know what sits behind the Artifactory remote repository.

    Organizations using private GitHub repositories must configure their
    Artifactory upstream as ``codeload.github.com`` (instead of ``github.com``)
    because Artifactory cannot follow GitHub's cross-host redirect (which
    carries short-lived tokens) to codeload.  When the upstream is
    ``codeload.github.com``, the required archive path is
    ``/{owner}/{repo}/zip/refs/heads/{ref}`` (no ``.zip`` extension).

    Args:
        host: Artifactory hostname (e.g., 'artifactory.example.com')
        prefix: Artifactory path prefix (e.g., 'artifactory/github')
        owner: Repository owner
        repo: Repository name
        ref: Git reference (branch or tag name)
        scheme: URL scheme (default 'https'; 'http' for local dev proxies)
        fold_case: Whether the declared upstream compares repository paths
            case-insensitively (``ArtifactoryRouter.proxy_path_folds_case``).

    Returns:
        Tuple of URLs to try in order. With ``fold_case`` and an ``owner`` or
        ``repo`` carrying uppercase characters, the same patterns are repeated
        for the all-lowercase path after the literal ones, because Artifactory
        paths are case-sensitive while such a host's repository casing is not
        part of package identity. Hosts where casing matters keep only the
        path as written (#5984).
    """
    literal = _archive_url_candidates(scheme, host, prefix, owner, repo, ref)
    candidates = literal
    # On a host whose repository casing is not part of package identity
    # (github.com, *.ghe.com), ``Owner/Repo`` and ``owner/repo`` are one
    # package, but an Artifactory path is case-sensitive and publishers commonly
    # write the lowercase one. Try the literal casing first -- an uppercase path
    # that really exists still wins -- then the lowercase one. Elsewhere the two
    # spellings can be two packages, so the path stays exactly as written.
    lowered_owner, lowered_repo = owner.lower(), repo.lower()
    if fold_case and (lowered_owner, lowered_repo) != (owner, repo):
        candidates += _archive_url_candidates(
            scheme, host, prefix, lowered_owner, lowered_repo, ref
        )
    return ArchiveUrls(candidates, len(literal))


def _archive_url_candidates(
    scheme: str, host: str, prefix: str, owner: str, repo: str, ref: str
) -> tuple:
    """Return the archive URLs to try for one exact ``owner``/``repo`` casing."""
    from apm_cli.core.host_providers import url_authority

    base = f"{scheme}://{url_authority(host)}/{prefix}/{owner}/{repo}"
    # GitLab archive filenames use only the project basename, even when the
    # project sits inside a subgroup (e.g. ``group/sub/pkg`` becomes
    # ``pkg-{ref}.zip``).  ``rsplit`` keeps the flat case unchanged.
    repo_basename = repo.rsplit("/", 1)[-1]
    if is_full_commit_sha(ref):
        return (
            f"{base}/archive/{ref}.zip",
            f"{base}/-/archive/{ref}/{repo_basename}-{ref}.zip",
            f"{base}/zip/{ref}",
        )

    return (
        # GitHub-style: /archive/refs/heads/{ref}.zip
        f"{base}/archive/refs/heads/{ref}.zip",
        # GitLab-style: /-/archive/{ref}/{basename}-{ref}.zip
        # GitLab keeps the raw ref (including slashes) as a path segment but replaces
        # slashes with dashes in the archive *filename*.  E.g. branch
        # ``feat/my-feature`` -> ``.../-/archive/feat/my-feature/repo-feat-my-feature.zip``.
        f"{base}/-/archive/{ref}/{repo_basename}-{ref.replace('/', '-')}.zip",
        # GitHub-style tags fallback
        f"{base}/archive/refs/tags/{ref}.zip",
        # codeload.github.com-style: /zip/refs/heads/{ref}
        # Required when Artifactory upstream is configured as codeload.github.com
        # (workaround for private repos where github.com redirects to codeload with tokens
        # that Artifactory cannot follow across hosts)
        f"{base}/zip/refs/heads/{ref}",
        f"{base}/zip/refs/tags/{ref}",
    )


# A registry proxy's archive paths are tried with the lowercase owner/repo only
# after a clean miss (#5984). An Artifactory path is case-sensitive, while a
# github.com or *.ghe.com repository's casing is not part of its identity:
# * the lowercase path is tried only when the caller's ``fold_case`` says the
#   declared upstream folds case (``ArtifactoryRouter.proxy_path_folds_case``);
# * only after EVERY literal path answered 404, so an auth refusal, a server
#   error or a network failure surfaces as itself;
# * on the same proxy host, prefix, scheme and headers: only owner/repo change.
# Once the lowercase path answers for a package, later lookups in the run try it
# first, so the resolver probe, the archive and its entries pay the misses once.
_FOLDED_WINNERS: set[tuple[str, ...]] = set()
_LITERAL_REFUSED: set[tuple[str, ...]] = set()


def casing_hint(owner: str, repo: str) -> str:
    """The sentence a proxy 404 adds when the declaration carries uppercase."""
    if f"{owner}/{repo}" == f"{owner}/{repo}".lower():
        return ""
    return (
        " The registry proxy's paths are case-sensitive: check that the owner/repo "
        f"spelling '{owner}/{repo}' matches the path the registry published."
    )


class ArchiveAttempts:
    """The archive URLs one lookup tries, in order, gated as the comment above states.

    *urls* is what ``build_artifactory_archive_url`` returned: its first
    ``literal_count`` URLs keep the declared casing (all of them for a plain
    tuple), the rest are the lowercase-path fallback. State is per dependency
    per run, keyed by its literal URLs, so the resolver probe, the entry fetch
    and the full archive share it: a literal refusal in any phase blocks the
    lowercase path in every later one. A *member* lookup (one file inside an
    archive) proves nothing about the archive itself: it never falls back and
    never records the lowercase path as the winner.
    """

    def __init__(self, urls: tuple, *, owner: str, repo: str, member: bool = False) -> None:
        self.owner, self.repo, self._member = owner, repo, member
        count = getattr(urls, "literal_count", len(urls))
        self.literal, self.folded = tuple(urls[:count]), tuple(urls[count:])
        self._key = self.literal
        self._literal_set = frozenset(self.literal)
        self.only_misses = True

    def __iter__(self) -> Iterator[str]:
        if self.folded and self._key in _FOLDED_WINNERS:
            # This run already proved the literal paths miss: no second sweep.
            yield from self.folded
            return
        yield from self.literal
        if self.folded and not self._member and self._clean_miss():
            yield from self.folded

    def _clean_miss(self) -> bool:
        return self.only_misses and self._key not in _LITERAL_REFUSED

    def observe(self, url: str, status: int | None) -> None:
        """Record one answer; ``None`` stands for a request that raised."""
        if url in self._literal_set:
            # A member 200 or 404 only says whether one file is in an archive.
            harmless = (200, 404) if self._member else (404,)
            if status not in harmless:
                self.only_misses = False
                if self.folded:
                    _LITERAL_REFUSED.add(self._key)
        elif status is not None and 200 <= status < 400:
            if not self._member:
                _FOLDED_WINNERS.add(self._key)
        elif status != 404:
            self.only_misses = False

    def refuse(self, url: str) -> None:
        """An archive answered but could not be used (bad or unsafe zip)."""
        if url not in self._literal_set:
            _FOLDED_WINNERS.discard(self._key)
        self.observe(url, None)

    def miss_hint(self) -> str:
        """The casing sentence for an all-404 failure, or ``""``."""
        return casing_hint(self.owner, self.repo) if self._clean_miss() else ""


def is_full_commit_sha(ref: str | None) -> bool:
    """Return whether *ref* is a complete hexadecimal commit SHA."""
    return bool(ref and re.fullmatch(r"[0-9a-fA-F]{40}", ref))


def is_valid_fqdn(hostname: str) -> bool:
    """Validate if a string is a valid Fully Qualified Domain Name (FQDN).

    Args:
        hostname: The hostname string to validate

    Returns:
        bool: True if the hostname is a valid FQDN, False otherwise

    Valid FQDN must:
    - Contain labels separated by dots
    - Labels must contain only alphanumeric chars and hyphens
    - Labels must not start or end with hyphens
    - Have at least one dot
    """
    if not hostname:
        return False

    hostname = hostname.split("/")[0]  # Remove any path components

    # Single regex to validate all FQDN rules:
    # - Starts with alphanumeric
    # - Labels only contain alphanumeric and hyphens
    # - Labels don't start/end with hyphens
    # - At least two labels (one dot)
    pattern = (
        r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)+$"
    )
    return bool(re.match(pattern, hostname))


_PARSER_DEPENDENT_URL_CHARS_RE = re.compile(r"[\\\x00-\x20\x7f]")


def has_parser_dependent_url_chars(url: str) -> bool:
    """Return whether *url* holds characters that URL parsers read differently.

    ``urllib`` keeps a backslash inside the authority, while WHATWG URL
    parsers (used by Node/Electron MCP clients) read it as a path separator,
    so the two can resolve different hosts for the same string. Whitespace
    and control characters are dropped or rejected inconsistently as well.
    """
    return bool(_PARSER_DEPENDENT_URL_CHARS_RE.search(url))


def unambiguous_https_hostname(url: str | None) -> str | None:
    """Return the lower-case host of an absolute ``https`` URL, else ``None``.

    The host is returned only when every common URL parser agrees on it: the
    scheme is ``https``, the authority has no userinfo, and the string has no
    parser-dependent characters. Callers deciding whether a credential may
    accompany a URL use this as the single host source.
    """
    if not isinstance(url, str) or not url or has_parser_dependent_url_chars(url):
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname
        parsed.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not hostname or "@" in parsed.netloc:
        return None
    return hostname.lower()


def sanitize_token_url_in_message(message: str, host: str | None = None) -> str:
    """Mask the user-info part of every URL in *message* as ``***@``.

    Renders through the shared user-info rule (utils/credential_rendering), so
    a part holding ``@`` or a space is masked whole; *host* is kept for callers
    and no longer narrows the masking.
    """
    from .credential_rendering import mask_text_userinfo

    del host
    return mask_text_userinfo(message)
