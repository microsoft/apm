"""Static parsing helpers of :class:`DependencyReference`, kept here so reference.py
stays under the length cap. The class exposes each as the same staticmethod; behaviour
is unchanged.
"""

from __future__ import annotations

import re
import urllib.parse

from ...cache.url_normalize import SCP_LIKE_RE
from ...utils.github_host import (
    is_artifactory_path,
    parse_artifactory_path,
    validate_ssh_user,
)
from ...utils.path_security import (
    validate_path_segments,
)
from .identity import (
    _DEFAULT_SCHEME_PORTS,
)


def parse_ssh_protocol_url(url: str):
    """Parse an ``ssh://`` protocol URL using ``urllib.parse.urlparse``.

    Unlike SCP shorthand (``git@host:path``), the ``ssh://`` form is a real
    URL that can carry a port. Parsing it via ``urlparse`` preserves the
    port and cleanly separates the fragment (``#ref``) from the path, so
    APM-specific ``@alias`` suffixes are handled without regex gymnastics.

    Supported forms:
        ssh://git@host/owner/repo.git
        ssh://git@host:7999/owner/repo.git
        ssh://git@host/owner/repo.git#ref
        ssh://git@host:7999/owner/repo.git#ref@alias
        ssh://git@host/owner/repo.git@alias

    Returns:
        ``(host, port, repo_url, reference, alias, user)`` or ``None`` if
        the input is not an ``ssh://`` URL. ``user`` defaults to ``"git"``
        when no userinfo is present.
    """
    if not url.startswith("ssh://"):
        return None

    # SECURITY: reject percent-encoded userinfo BEFORE urlparse decodes it.
    # ``urlparse('ssh://%2DoProxyCommand=evil@host/repo').username`` returns
    # ``-oProxyCommand=evil`` which would smuggle SSH options past the
    # allowlist in validate_ssh_user. We inspect the raw substring between
    # ``ssh://`` and the first ``@`` (which terminates the userinfo per
    # RFC 3986) and reject any ``%`` there. There is no legitimate need for
    # percent-encoding in a real SSH username.
    userinfo_match = re.match(r"^ssh://([^@/?#]+)@", url)
    if userinfo_match and "%" in userinfo_match.group(1):
        raise ValueError(
            "Percent-encoded characters are not allowed in SSH userinfo. "
            "Use the literal username (e.g. 'ssh://myuser@host/...')."
        )

    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port  # int or None
    # Normalise default SSH port so ssh://host:22/... matches ssh://host/...
    if port == _DEFAULT_SCHEME_PORTS.get("ssh"):
        port = None
    path = parsed.path.lstrip("/")
    fragment = parsed.fragment

    # Userinfo: validate or default to "git". urlparse exposes ``username``
    # already percent-decoded; the pre-check above guarantees no decoding
    # actually happened, so what we see equals what was on the wire.
    raw_user = parsed.username
    ssh_user = validate_ssh_user(raw_user) if raw_user else "git"

    reference: str | None = None
    alias: str | None = None

    # Fragment holds "ref" or "ref@alias"
    if fragment:
        if "@" in fragment:
            ref_part, alias_part = fragment.rsplit("@", 1)
            reference = ref_part.strip() or None
            alias = alias_part.strip() or None
        else:
            reference = fragment.strip() or None

    # Bare "@alias" (no #ref) still lives on the path
    if alias is None and "@" in path:
        path, alias_part = path.rsplit("@", 1)
        alias = alias_part.strip() or None

    if path.endswith(".git"):
        path = path[:-4]

    repo_url = path.strip()

    # Security: reject traversal sequences in SSH repo paths
    validate_path_segments(repo_url, context="SSH repository path", reject_empty=True)

    return host, port, repo_url, reference, alias, ssh_user


def parse_host_type(raw: object) -> str | None:
    """Parse the optional object-form ``type`` host-kind hint.

    Values come from the canonical host-provider registry. Unknown hints
    fail closed rather than silently selecting a generic transport.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("'type' field must be a non-empty string")
    value = raw.strip().lower()
    from apm_cli.core.host_providers import accepted_host_types

    supported = accepted_host_types()
    if value not in supported:
        raise ValueError(f"'type' field supports {', '.join(supported)}; got {raw!r}")
    return value


def parse_ssh_url(dependency_str: str):
    """Parse an SCP-shorthand SSH URL (``<user>@host:owner/repo``).

    Accepts any SSH username (not just ``git``), so EMU and custom GHE
    SSH accounts (e.g. ``enterprise-user@ghe.corp.com:org/repo``) parse
    correctly. SCP shorthand cannot carry a port (``:`` is the path
    separator), so the returned port is always ``None``. For custom SSH
    ports, use the ``ssh://`` URL form which is handled by
    ``_parse_ssh_protocol_url``.

    Returns:
        ``(host, port, repo_url, reference, alias)`` or *None* if not an SCP URL.
    """
    ssh_match = SCP_LIKE_RE.match(dependency_str)
    if not ssh_match:
        return None

    user = ssh_match.group("user")
    host = ssh_match.group("host")
    ssh_repo_part = ssh_match.group("path")

    reference = None
    alias = None

    if "@" in ssh_repo_part:
        ssh_repo_part, alias = ssh_repo_part.rsplit("@", 1)
        alias = alias.strip()

    if "#" in ssh_repo_part:
        repo_part, reference = ssh_repo_part.rsplit("#", 1)
        reference = reference.strip()
    else:
        repo_part = ssh_repo_part

    had_git_suffix = repo_part.endswith(".git")
    if had_git_suffix:
        repo_part = repo_part[:-4]

    repo_url = repo_part.strip()

    # SCP syntax (git@host:path) uses ':' as the path separator, so it
    # cannot carry a port.  Detect when the first segment is a valid TCP
    # port number (1-65535) and raise an actionable error instead of
    # silently misparsing the port as part of the repo path.
    segments = repo_url.split("/", 1)
    first_segment = segments[0]
    if re.fullmatch(r"[0-9]+", first_segment):
        port_candidate = int(first_segment)
        if 1 <= port_candidate <= 65535:
            remaining_path = segments[1] if len(segments) > 1 else ""
            if remaining_path:
                git_suffix = ".git" if had_git_suffix else ""
                ref_suffix = f"#{reference}" if reference else ""
                alias_suffix = f"@{alias}" if alias else ""
                suggested = f"ssh://{user}@{host}:{port_candidate}/{remaining_path}{git_suffix}{ref_suffix}{alias_suffix}"
                raise ValueError(
                    f"It looks like '{first_segment}' in '{user}@{host}:{repo_url}' "
                    f"is a port number, but SCP-style URLs (<user>@host:path) cannot "
                    f"carry a port. Use the ssh:// URL form instead:\n"
                    f"  {suggested}"
                )
            else:
                raise ValueError(
                    f"It looks like '{first_segment}' in '{user}@{host}:{first_segment}' "
                    f"is a port number, but no repository path follows it. "
                    f"SCP-style URLs (<user>@host:path) cannot carry a port. "
                    f"Use the ssh:// URL form: ssh://{user}@{host}:{port_candidate}/<owner>/<repo>.git"
                )

    # Security: reject traversal sequences in SSH repo paths
    validate_path_segments(repo_url, context="SSH repository path", reject_empty=True)

    ssh_user = validate_ssh_user(user)
    return host, None, repo_url, reference, alias, ssh_user


def extract_artifactory_prefix(dependency_str, host):
    """Extract the Artifactory VCS prefix from the original dependency string.

    Returns:
        The prefix string (e.g. ``"artifactory/github"``) or ``None``.
    """
    _art_str = dependency_str.split("#")[0].split("@")[0]
    # Strip scheme if present (e.g., https://host/artifactory/...)
    if "://" in _art_str:
        _art_str = _art_str.split("://", 1)[1]
    # The host was normalised at parse (#5608); strip its written spelling.
    _art_segs = re.sub(rf"{re.escape(host)}\.?/", "", _art_str, count=1, flags=re.I).split("/")
    if is_artifactory_path(_art_segs):
        art_result = parse_artifactory_path(_art_segs)
        if art_result:
            return art_result[0]
    return None
