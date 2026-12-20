"""Validated transport identity for marketplace registration sources.

This module is the only marketplace-layer owner of source syntax.  It keeps
the persisted fetch transport distinct from the normalized host and port used
for comparison and host classification.
"""

from __future__ import annotations

import hashlib
import os.path
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from apm_cli.cache.url_normalize import SCP_LIKE_RE, normalize_repo_url
from apm_cli.core.host_providers import url_authority
from apm_cli.core.remediation import MARKETPLACE_HOST_CONFLICT
from apm_cli.utils.github_host import (
    default_host,
    is_github_hostname,
    is_valid_fqdn,
    validate_ssh_user,
)
from apm_cli.utils.path_security import decode_url_path_segments, validate_path_segments

if TYPE_CHECKING:
    from apm_cli.marketplace.models import MarketplaceSource

_SCP_PREFIX_RE = re.compile(r"^[^/@:\s]+@(?:\[[^\]]+\]|[^/:\s]+):")


@dataclass(frozen=True)
class MarketplaceSourceIdentity:
    """A validated marketplace source with fetch and comparison identities."""

    url: str
    kind: str
    host: str | None
    port: int | None
    transport: str


def parse_marketplace_source(
    source: str, host_flag: str | None = None
) -> MarketplaceSourceIdentity:
    """Parse and validate a marketplace source before host classification.

    The returned URL is safe to persist and pass to Git.  For explicit SSH,
    it preserves the validated user, bracketed host, port, path case, and
    optional ``.git`` suffix exactly as entered, except that ``ssh`` is
    lowercased as required by URL scheme comparison.
    """
    raw = (source or "").strip()
    if not raw:
        raise ValueError("Empty source argument")
    if any(ord(char) < 32 for char in raw):
        raise ValueError("Source argument contains invalid control characters")
    if host_flag is not None and not is_valid_fqdn(host_flag.strip().lower()):
        raise ValueError(
            f"Invalid host: '{host_flag}'. Expected a valid host FQDN (for example, 'github.com')."
        )

    if _looks_like_local_marketplace_source(raw):
        url = raw if raw.lower().startswith("file://") else f"file://{_expand_local_path(raw)}"
        return MarketplaceSourceIdentity(url, "local", None, None, "local")

    lowered = raw.lower()
    if lowered.startswith("http://"):
        raise ValueError("Insecure HTTP URL rejected. Use HTTPS for marketplace registration.")
    if lowered.startswith("ssh://"):
        identity = _parse_ssh_url(raw, host_flag)
        from ..core.ssh_origins import note_ssh_origin

        note_ssh_origin(identity.host, identity.port)  # an SSH port (#7253)
        return identity

    if "?" in raw and _SCP_PREFIX_RE.match(raw):
        raise ValueError("SSH URLs cannot include queries; remove the query and use --ref REF.")

    scp_match = SCP_LIKE_RE.fullmatch(raw)
    if scp_match:
        if "#" in raw:
            raise ValueError("SSH URL fragments are not supported; use --ref REF instead.")
        user = scp_match.group("user")
        host = scp_match.group("host")
        path = scp_match.group("path")
        validate_ssh_user(user)
        _validate_remote_path(path, context="marketplace SSH path")
        normalized_host = _comparison_host(host)
        return MarketplaceSourceIdentity(
            raw,
            "git",
            normalized_host,
            None,
            "scp",
        )

    if lowered.startswith("https://"):
        return _parse_https_url(raw, host_flag)

    return _parse_shorthand(raw, host_flag)


def marketplace_origin(source: MarketplaceSource) -> str:
    """Return the canonical catalog origin that the lockfile records as ``source_url``.

    The origin identifies the catalog independently of its machine-local alias.
    A hosted ``marketplace.json`` URL is recorded as registered. A Git catalog
    is recorded as its repository URL without userinfo, default port, trailing
    ``/`` or ``.git``, with a lowercase host. A local filesystem catalog has no
    portable origin and returns ``""``.
    """
    if not source.url or source.kind == "local":
        return ""
    if source.kind == "url":
        return source.url
    scheme, _, rest = normalize_repo_url(source.url).partition("://")
    authority, slash, path = rest.partition("/")
    return f"{scheme}://{authority.rpartition('@')[2]}{slash}{path}"


def same_marketplace_origin(left: str | None, right: str | None) -> bool:
    """Return whether two recorded catalog origins name the same catalog.

    Comparison ignores the transport (HTTPS or SSH), userinfo, default ports,
    a trailing ``.git`` and host case, so a lock written before origins were
    canonicalized still matches its registration.
    """
    if not left or not right:
        return False
    return _origin_comparison_key(left) == _origin_comparison_key(right)


def same_marketplace_catalog(left: MarketplaceSource, right: MarketplaceSource) -> bool:
    """Return whether two registrations name the same catalog: origin and catalog path.

    The lockfile records only the origin (``source_url``), so the fail-closed
    lock check compares origins alone; a catalog moved to another path in the
    same repository is not detectable from the lock until the path is locked.
    """
    return left.path == right.path and same_marketplace_origin(
        marketplace_origin(left), marketplace_origin(right)
    )


def catalog_pin_identity(source: MarketplaceSource) -> str:
    """Return the identity a plugin ref pin is scoped to: the catalog, never its alias.

    Equivalent spellings of one catalog (HTTPS or SSH, userinfo, default port,
    a trailing ``.git``, host case) share an identity, as in
    :func:`same_marketplace_catalog`. A local catalog is identified by its
    resolved filesystem location and catalog path, and a hosted catalog file
    by its URL, so neither can share pins with a Git-backed catalog.
    """
    if source.kind == "local":
        return f"local:{os.path.realpath(source.local_path)}:{source.path}"
    if source.kind == "url":
        # A hosted file: only the authority is case-insensitive; path and query name it.
        parts = urlsplit(marketplace_origin(source))
        port = f":{parts.port}" if parts.port not in (None, 443) else ""
        query = f"?{parts.query}" if parts.query else ""
        return pin_identity_key(f"url:{(parts.hostname or '').lower()}{port}{parts.path}{query}")
    return pin_identity_key(f"{_origin_comparison_key(marketplace_origin(source))}:{source.path}")


_HASHED_QUERY = re.compile(r"sha256:[0-9a-f]{64}")


def pin_identity_key(identity: str) -> str:
    """Return the normal form a catalog pin identity is stored under (#5169).

    A hosted catalog's query is replaced by its SHA-256, so it still selects
    its own pins but never reaches the pins file; a GitHub owner/repo path is
    case-folded, as GitHub resolves it. Idempotent, so stored keys of an older
    APM migrate by the same rule.
    """
    if identity.startswith("url:"):
        base, sep, query = identity.partition("?")
        if not sep or _HASHED_QUERY.fullmatch(query):
            return identity
        return f"{base}?sha256:{hashlib.sha256(query.encode('utf-8')).hexdigest()}"
    authority, slash, rest = identity.partition("/")
    if identity.startswith("local:") or not slash:
        return identity
    if not is_github_hostname(authority.rpartition("@")[2].partition(":")[0]):
        return identity
    repo, colon, catalog_path = rest.partition(":")
    return f"{authority.lower()}/{repo.lower()}{colon}{catalog_path}"


def marketplace_policy_subject(origin_or_pattern: str) -> str:
    """Return the ``host/path`` key ``marketplace.allow`` matches an origin by.

    Applied to both sides: a recorded origin and an allow pattern, which may
    be written with or without a scheme (``github.com/contoso/*``). Transport,
    userinfo, default ports, a trailing ``.git`` and host case are ignored, as
    in :func:`same_marketplace_origin`.
    """
    value = origin_or_pattern.strip()
    if "://" not in value and not SCP_LIKE_RE.match(value):
        value = f"https://{value}"
    return _origin_comparison_key(value)


def _origin_comparison_key(origin: str) -> str:
    _scheme, _, rest = normalize_repo_url(origin).partition("://")
    authority, slash, path = rest.partition("/")
    key = f"{authority.rpartition('@')[2]}{slash}{path}"
    # A hosted catalog URL's query can select a different catalog; keep it.
    try:
        query = urlsplit(origin).query
    except ValueError:
        query = ""
    return f"{key}?{query}" if query else key


def admit_marketplace_catalog_path(path: str) -> str:
    """Validate a repository-relative catalog path and return its normal form.

    The path selects one ``marketplace.json`` inside a git-backed marketplace
    repository (Claude Code's ``path`` field on ``github``/``git`` marketplace
    sources). It must stay inside the repository: no absolute or drive paths,
    no ``.``/``..`` segments (including percent-encoded ones), no backslashes,
    no URL query or fragment characters (``?``, ``#``), and it must name a
    ``.json`` file. A single leading ``./`` is dropped.

    Raises:
        ValueError: The path is not a string, is empty, escapes the
            repository, or does not name a JSON file.
    """
    if path is not None and not isinstance(path, str):
        raise ValueError("catalog path must be a string")
    raw = (path or "").strip()
    if not raw:
        raise ValueError("catalog path is empty")
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError("catalog path contains control characters")
    if "\\" in raw:
        raise ValueError("catalog path must use forward slashes")
    if "?" in raw or "#" in raw:
        raise ValueError("catalog path must not contain '?' or '#'")
    if raw.startswith("/") or (len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":"):
        raise ValueError("catalog path must be relative to the repository root")
    if raw.startswith("./"):
        raw = raw[2:]
    if not raw.lower().endswith(".json"):
        raise ValueError("catalog path must name a marketplace JSON file")
    try:
        validate_path_segments(raw, context="catalog path", reject_empty=True)
    except ValueError as exc:
        if "traversal" in str(exc):
            raise ValueError(
                f"catalog path '{raw}' contains a traversal segment; "
                "it must stay inside the repository"
            ) from exc
        raise ValueError(f"catalog path '{raw}' contains an empty segment") from exc
    return raw


def _parse_ssh_url(raw: str, host_flag: str | None) -> MarketplaceSourceIdentity:
    """Validate a fully qualified SSH URL without rewriting its transport."""
    normalized_url = f"ssh://{raw[len('ssh://') :]}"
    authority = _authority(normalized_url)
    if authority.count("@") > 1:
        raise ValueError("SSH URL has invalid userinfo")
    if "@" in authority:
        userinfo = authority.split("@", 1)[0]
        if "%" in userinfo:
            raise ValueError("Percent-encoded characters are not allowed in SSH userinfo")
        if ":" in userinfo:
            raise ValueError(
                "SSH URL must not include a password; configure SSH authentication instead."
            )
    if "%" in authority.rsplit("@", 1)[-1]:
        raise ValueError("Percent-encoded characters are not allowed in SSH hosts or ports")

    try:
        parsed = urlsplit(normalized_url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("SSH URL has an invalid host or port") from exc

    if not host:
        raise ValueError("SSH URL is missing a host")
    if parsed.query:
        raise ValueError("SSH URL must not include a query")
    if parsed.fragment:
        raise ValueError("SSH URL fragments are not supported; use --ref REF instead.")
    if parsed.password is not None:
        raise ValueError(
            "SSH URL must not include a password; configure SSH authentication instead."
        )
    if parsed.username:
        validate_ssh_user(parsed.username)
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("SSH URL has an invalid port")

    _validate_remote_path(
        parsed.path,
        context="marketplace SSH URL path",
        require_absolute=True,
    )
    normalized_host = _comparison_host(host)
    return MarketplaceSourceIdentity(
        normalized_url,
        "git",
        normalized_host,
        port,
        "ssh",
    )


def _parse_https_url(raw: str, host_flag: str | None) -> MarketplaceSourceIdentity:
    """Validate an HTTPS source, then classify the already-parsed host."""
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("HTTPS URL has an invalid host or port") from exc
    if not host:
        raise ValueError("HTTPS URL is missing a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("HTTPS marketplace URLs must not include userinfo")

    _validate_remote_path(parsed.path, context="marketplace URL path", require_absolute=True)
    normalized_host = _comparison_host(host)
    _reject_conflicting_host(host_flag, normalized_host, raw)
    kind = _kind_for_host(normalized_host, port)
    path_segments = [segment for segment in parsed.path.split("/") if segment]
    if kind in {"github", "gitlab"} and len(path_segments) < 2:
        raise ValueError("Invalid marketplace URL: expected an OWNER/REPO path")
    return MarketplaceSourceIdentity(raw, kind, normalized_host, port, "https")


def _parse_shorthand(raw: str, host_flag: str | None) -> MarketplaceSourceIdentity:
    """Build a validated HTTPS identity from shorthand source syntax."""
    segments = list(decode_url_path_segments(raw, context="marketplace shorthand"))
    if len(segments) < 2:
        raise ValueError(
            "Invalid format. Expected OWNER/REPO, HOST/OWNER/REPO, a full HTTPS URL, "
            "a local path, or an SSH URL."
        )

    embedded_host: str | None = None
    if is_valid_fqdn(segments[0]):
        if len(segments) < 3:
            raise ValueError("Invalid format: HOST shorthand requires HOST/OWNER/REPO")
        embedded_host = segments.pop(0).lower()

    repo = segments[-1]
    owner = "/".join(segments[:-1])
    validate_path_segments(owner, context="marketplace owner path", reject_empty=True)
    validate_path_segments(repo, context="marketplace repo name", reject_empty=True)
    _reject_conflicting_host(host_flag, embedded_host, raw)

    resolved_host = (host_flag or "").strip().lower() or embedded_host or default_host()
    kind = _kind_for_host(resolved_host, None)
    return MarketplaceSourceIdentity(
        f"https://{url_authority(resolved_host)}/{owner}/{repo}",
        kind,
        resolved_host,
        None,
        "https",
    )


def _kind_for_host(host: str, port: int | None) -> str:
    """Classify a syntactically validated host through the auth owner."""
    from apm_cli.core.auth import AuthResolver

    host_kind = AuthResolver.classify_host(host, port=port).kind
    if host_kind in {"github", "ghe_cloud", "ghes"}:
        return "github"
    if host_kind == "gitlab":
        return "gitlab"
    if host_kind == "ado":
        return "ado"
    return "git"


def _validate_remote_path(path: str, *, context: str, require_absolute: bool = False) -> None:
    """Reject malformed encodings and path forms that alter Git's target."""
    if not path or path == "/":
        raise ValueError(f"{context} is missing a repo path")
    if require_absolute:
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError(f"{context} must begin with one repository path separator")
    decoded_segments = decode_url_path_segments(path, context=context)
    validate_path_segments(
        "/".join(decoded_segments),
        context=context,
        reject_empty=True,
    )


def _authority(url: str) -> str:
    """Return the raw authority section of a syntactically SSH-shaped URL."""
    remainder = url[len("ssh://") :]
    return re.split(r"[/?#]", remainder, maxsplit=1)[0]


def _comparison_host(host: str) -> str:
    """Normalize only the host comparison identity, not the stored transport."""
    return host.strip().lower()


def _reject_conflicting_host(host_flag: str | None, embedded_host: str | None, source: str) -> None:
    if host_flag and embedded_host and host_flag.strip().lower() != embedded_host:
        import shlex

        raise ValueError(
            "Conflicting host: --host does not match the host embedded in SOURCE.\n"
            f"{MARKETPLACE_HOST_CONFLICT.bind(source=shlex.quote(source)).sentence()}"
        )


def is_shorthand_marketplace_source(raw: str) -> bool:
    """Return whether *raw* is ``OWNER/REPO`` or ``HOST/OWNER/REPO`` shorthand."""
    return not (
        "://" in raw or _looks_like_local_marketplace_source(raw) or _SCP_PREFIX_RE.match(raw)
    )


def _looks_like_local_marketplace_source(raw: str) -> bool:
    """Return whether *raw* is a local filesystem source."""
    if raw.lower().startswith("file://"):
        return True
    if (
        raw.startswith(("/", "./", "../", "~/", ".\\", "..\\", "~\\"))
        or raw == "~"
        or (raw.startswith(".") and ("/" in raw or "\\" in raw))
    ):
        return True
    return len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("\\", "/")


def _expand_local_path(raw: str) -> str:
    """Expand a local path without resolving symlinks."""
    return os.path.abspath(os.path.expanduser(raw))
