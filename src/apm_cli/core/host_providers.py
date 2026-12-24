"""Canonical registry for remote Git host capabilities."""

from __future__ import annotations

import os
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from apm_cli.utils.github_host import (
    is_azure_devops_hostname,
    is_gitlab_hostname,
    is_valid_fqdn,
    predicate_github_host,
)

ApiBaseBuilder = Callable[[str], str]
HostMatcher = Callable[[str], bool]


@dataclass(frozen=True)
class GitTransportPolicy:
    """Describe the Git credential posture for one resolved remote."""

    use_resolved_credentials: bool
    allow_native_credential_lookup: bool = True
    preserve_config_isolation: bool = False
    suppress_credential_helpers: bool = False
    reject_https_downgrade: bool = False
    # An origin declared by an ssh:// source: the child also gets an empty HOME.
    isolate_home: bool = False


@dataclass(frozen=True)
class HostProviderDescriptor:
    """Describe host classification, credentials, and API capabilities."""

    kind: str
    matcher: HostMatcher
    api_base: ApiBaseBuilder
    has_public_repos: bool
    credential_purpose: str
    allow_credential_helper: bool = True
    manifest_types: tuple[str, ...] = ()
    # An anonymous 404 may hide a private repository (it answers "not found",
    # not a challenge), so an anonymous-first leg may escalate on it. Azure
    # DevOps answers a challenge, so its 404 is a real "not found" (#5672 R185).
    masks_private_as_not_found: bool = True

    def build_api_base(self, host: str, port: int | None = None) -> str:
        """Return the provider API base, preserving a self-hosted port."""
        base = self.api_base(host)
        if port is None:
            return base
        parsed = urllib.parse.urlsplit(base)
        if parsed.hostname != host.lower() or parsed.port is not None:
            return base
        netloc = url_authority(parsed.hostname, port)
        return urllib.parse.urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
        )


def _github_api(_host: str) -> str:
    return "https://api.github.com"


def _ado_api(host: str) -> str:
    if host in {"dev.azure.com", "ssh.dev.azure.com"} or host.endswith(".visualstudio.com"):
        return "https://dev.azure.com"
    if not is_valid_fqdn(host):
        raise ValueError(f"Invalid Azure DevOps Server host: {host!r}")
    return f"https://{url_authority(host)}"


def _api_v3(host: str) -> str:
    return f"https://{url_authority(host)}/api/v3"  # an IPv6 host stays bracketed


def bare_host(host: str) -> str:
    """Lowercase hostname without a scheme (``GITHUB_HOST`` may carry one) or trailing dot."""
    if "://" in host:
        host = urllib.parse.urlsplit(host).hostname or ""
    return host.lower().rstrip(".")


PUBLIC_GITHUB_URL = "https://github.com"


def normalize_github_url(value: str | None) -> str:
    """``GITHUB_URL`` as ``scheme://host[:port][/path]`` with a bare host (#5592).

    The host goes through :func:`bare_host` (case, trailing dot); the scheme is
    lowercased and trailing slashes, credentials, query and fragment are
    dropped. Empty means public GitHub; an unparseable value is returned as
    written so the caller's own error names it.
    """
    text = (value or "").strip().rstrip("/")
    if not text:
        return PUBLIC_GITHUB_URL
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        return text
    if not parts.scheme or not parts.hostname:
        return text
    return f"{parts.scheme.lower()}://{url_authority(parts.hostname, port)}{parts.path.rstrip('/')}"


def url_authority(hostname: str, port: int | None = None) -> str:
    """``host[:port]`` for an outbound URL: the one authority formatter (#7236).

    The host keeps its case as written (lock rows, cache keys and credential-helper
    matching read it); a scheme or trailing dot is dropped, a ``host:port`` or
    ``[v6]`` input is split, and an IPv6 host is bracketed. An explicit *port* wins.
    Case is normalised only where origins are compared.
    """
    host = hostname.strip()
    if "://" in host:
        host = urllib.parse.urlsplit(host).netloc.rpartition("@")[2]
    if host.startswith("[") and "]" in host:
        host, _, rest = host[1:].partition("]")
        if not port and rest[:1] == ":" and rest[1:].isdigit():
            port = int(rest[1:])
    elif host.count(":") == 1 and host.partition(":")[2].isdigit():
        host, _, digits = host.partition(":")
        port = port or int(digits)
    host = host.rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


def known_hosts_entry(hostname: str, port: int | None = None) -> str:
    """The name OpenSSH keys an SSH endpoint by in ``~/.ssh/known_hosts``.

    ``host`` on the default port 22 (an IPv6 host unbracketed), ``[host]:port``
    otherwise. Not a URL authority: ``ssh-keygen -R`` and ``ssh-keyscan`` output
    use this form.
    """
    if not port or port == 22:
        return url_authority(hostname).strip("[]")
    # The owner forms host:port; known_hosts brackets the host part.
    authority = url_authority(hostname, port)
    name, _, number = authority.rpartition(":")
    return f"[{name.strip('[]')}]:{number}"


GITHUB_URL_HINT = "GITHUB_URL takes an http(s) URL such as https://github.example.com"


class InvalidGitHubUrlError(ValueError):
    """``GITHUB_URL`` names no http(s) authority (R119); refused before any request."""


def parse_github_url(value: str | None) -> str:
    """``GITHUB_URL`` normalised, or :class:`InvalidGitHubUrlError` without an http(s) host.

    Schemeless, protocol-relative (``//host``) and backslash forms have no
    http(s) authority and are refused; the message never repeats the value,
    which may carry credentials in any position.
    """
    text = (value or "").strip()
    if not text:
        return PUBLIC_GITHUB_URL
    url = normalize_github_url(text)
    try:
        parts = urllib.parse.urlsplit(url)
        _ = parts.port  # an out-of-range or non-numeric port raises ValueError
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname)
    except ValueError:
        valid = False
    if not valid:
        raise InvalidGitHubUrlError(GITHUB_URL_HINT)
    return url


def is_public_github_host(host: str) -> bool:
    """Whether *host* is public GitHub: github.com, *.github.com or githubusercontent.com."""
    host = bare_host(host)
    return host in {"github.com", "githubusercontent.com"} or host.endswith(
        (".github.com", ".githubusercontent.com")
    )


def configured_github_url(default: str = PUBLIC_GITHUB_URL) -> str:
    """The single reader of ``GITHUB_URL``, validated and normalised; *default* when unset."""
    raw = os.environ.get("GITHUB_URL", "")
    return parse_github_url(raw) if raw.strip() else default


_GHE_CLOUD_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.ghe\.com$")


def _ghe_cloud_api(host: str) -> str:
    """GHE.com REST and GraphQL base: ``https://api.<subdomain>.ghe.com``.

    Ref: https://docs.github.com/en/enterprise-cloud@latest/admin/data-residency/about-github-enterprise-cloud-with-data-residency#api-access
    A scheme (``GITHUB_HOST`` may carry one) and a trailing dot are dropped
    first. Only a single-label ``<subdomain>.ghe.com`` derives a base; any other
    ``*.ghe.com`` name (``api.<subdomain>.ghe.com``, nested labels) fails closed.
    """
    host = bare_host(host)
    if not _GHE_CLOUD_HOST.fullmatch(host):
        raise ValueError(f"Invalid GHE.com host: {host!r}")
    return f"https://api.{host}"


def _gitlab_api(host: str) -> str:
    return (
        "https://gitlab.com/api/v4"
        if host == "gitlab.com"
        else f"https://{url_authority(host)}/api/v4"
    )


def _matches_github(host: str) -> bool:
    return host == "github.com"


def _matches_ghe_cloud(host: str) -> bool:
    return host.endswith(".ghe.com")


def _matches_ado(host: str) -> bool:
    return is_azure_devops_hostname(host)


def _matches_ghes(host: str) -> bool:
    configured = predicate_github_host()
    return bool(
        configured
        and configured == host
        and configured not in {"github.com", "gitlab.com"}
        and not configured.endswith(".ghe.com")
        and not is_azure_devops_hostname(configured)
        and is_valid_fqdn(configured)
    )


def _matches_gitlab(host: str) -> bool:
    return is_gitlab_hostname(host)


def _matches_any(_host: str) -> bool:
    return True


_HOST_PROVIDERS = (
    HostProviderDescriptor(
        kind="github",
        matcher=_matches_github,
        api_base=_github_api,
        has_public_repos=True,
        credential_purpose="modules",
    ),
    HostProviderDescriptor(
        kind="ghe_cloud",
        matcher=_matches_ghe_cloud,
        api_base=_ghe_cloud_api,
        has_public_repos=False,
        credential_purpose="modules",
    ),
    HostProviderDescriptor(
        kind="ado",
        matcher=_matches_ado,
        api_base=_ado_api,
        has_public_repos=False,
        credential_purpose="ado_modules",
        allow_credential_helper=False,
        masks_private_as_not_found=False,
    ),
    HostProviderDescriptor(
        kind="ghes",
        matcher=_matches_ghes,
        api_base=_api_v3,
        has_public_repos=True,
        credential_purpose="modules",
    ),
    HostProviderDescriptor(
        kind="gitlab",
        matcher=_matches_gitlab,
        api_base=_gitlab_api,
        has_public_repos=True,
        credential_purpose="gitlab_modules",
        manifest_types=("gitlab",),
    ),
    HostProviderDescriptor(
        kind="generic",
        matcher=_matches_any,
        api_base=_api_v3,
        has_public_repos=True,
        credential_purpose="generic_modules",
    ),
)

HOST_PROVIDERS = MappingProxyType({provider.kind: provider for provider in _HOST_PROVIDERS})


def masks_private_as_not_found(kind: str) -> bool:
    """Whether an anonymous 404 from a *kind* host may hide a private repository.

    The single owner of this decision: ``classify_auth_outcome`` reads it, and
    an unregistered kind (for example a catalog) never masks.
    """
    provider = HOST_PROVIDERS.get(kind)
    return provider is not None and provider.masks_private_as_not_found


def github_api_base(host: str, port: int | None = None) -> str:
    """Return the REST API base for a GitHub-family *host* (the single owner).

    ``github.com`` -> ``https://api.github.com``; ``<subdomain>.ghe.com`` ->
    ``https://api.<subdomain>.ghe.com`` (raises ``ValueError`` for any other
    ``*.ghe.com`` name); every other host (GitHub Enterprise Server) ->
    ``https://<host>[:port]/api/v3``.
    """
    normalized = bare_host(host)
    if _matches_github(normalized):
        return HOST_PROVIDERS["github"].build_api_base(normalized, port)
    if _matches_ghe_cloud(normalized):
        return HOST_PROVIDERS["ghe_cloud"].build_api_base(normalized, port)
    return HOST_PROVIDERS["ghes"].build_api_base(normalized, port)


_BACKEND_FACTORIES: dict[str, type[Any]] = {}


def host_provider_descriptors() -> tuple[HostProviderDescriptor, ...]:
    """Return providers in classification precedence order."""
    return _HOST_PROVIDERS


def accepted_host_types() -> tuple[str, ...]:
    """Return manifest host-type hints accepted by the registry."""
    return tuple(host_type for provider in _HOST_PROVIDERS for host_type in provider.manifest_types)


def git_transport_policy(host_kind: str, remote_url: str) -> GitTransportPolicy:
    """Return the canonical credential policy for a host and Git transport.

    Recognized providers retain APM-managed hardened credentials. Generic HTTPS
    delegates only to native Git credential helpers, while plaintext HTTP
    suppresses every credential channel. Generic SSH is token-free and lets
    AuthResolver preserve its noninteractive SSH command.
    """
    from .ssh_origins import is_ssh_origin

    if is_ssh_origin(remote_url):
        # The port came from an ssh:// source: nothing is attached (#7253).
        return GitTransportPolicy(
            use_resolved_credentials=False,
            allow_native_credential_lookup=False,
            preserve_config_isolation=True,
            suppress_credential_helpers=True,
            isolate_home=True,
        )
    scheme = urllib.parse.urlsplit(remote_url).scheme.lower()
    if host_kind == "ado":
        return GitTransportPolicy(
            use_resolved_credentials=scheme == "https",
            allow_native_credential_lookup=False,
            preserve_config_isolation=True,
            suppress_credential_helpers=True,
            reject_https_downgrade=scheme == "https",
        )
    if scheme == "http":
        return GitTransportPolicy(
            use_resolved_credentials=False,
            allow_native_credential_lookup=False,
            preserve_config_isolation=True,
            suppress_credential_helpers=True,
        )
    if host_kind != "generic" and scheme == "https":
        return GitTransportPolicy(
            use_resolved_credentials=True,
            reject_https_downgrade=True,
        )
    if scheme == "https":
        return GitTransportPolicy(
            use_resolved_credentials=False,
            allow_native_credential_lookup=False,
            reject_https_downgrade=True,
        )
    return GitTransportPolicy(
        use_resolved_credentials=False,
        allow_native_credential_lookup=False,
    )


def git_transport_cache_key(remote_url: str | None) -> str:
    """Return the transport discriminator used by AuthResolver's cache."""
    if remote_url is None:
        return ""
    scheme = urllib.parse.urlsplit(remote_url).scheme.lower()
    return scheme or "ssh"


def classify_host_provider(
    host: str,
    *,
    host_type: str | None = None,
) -> HostProviderDescriptor:
    """Classify one host through the canonical provider registry (case, trailing dot)."""
    normalized_host = bare_host(host)
    normalized_type = host_type.strip().lower() if isinstance(host_type, str) else ""
    recognized = next(
        (
            provider
            for provider in _HOST_PROVIDERS
            if provider.kind != "generic" and provider.matcher(normalized_host)
        ),
        None,
    )
    if recognized is not None:
        if normalized_type and normalized_type not in recognized.manifest_types:
            raise ValueError(
                f"Dependency host type {normalized_type!r} conflicts with "
                f"recognized {recognized.kind!r} host {host!r}"
            )
        return recognized
    if normalized_type:
        for provider in _HOST_PROVIDERS:
            if normalized_type in provider.manifest_types:
                if not provider.matcher(normalized_host):
                    # Manifest type controls API routing, not credential trust.
                    return replace(provider, credential_purpose="generic_modules")
                return provider
        supported = ", ".join(accepted_host_types()) or "(none)"
        raise ValueError(
            f"Unsupported dependency host type: {normalized_type}. Supported values: {supported}"
        )
    for provider in _HOST_PROVIDERS:
        if provider.matcher(normalized_host):
            return provider
    raise RuntimeError(f"No host provider registered for {host!r}")


def effective_host_provider_identity(
    host: str,
    *,
    host_type: str | None = None,
) -> tuple[str, str]:
    """Return the backend and credential-route identity for one remote host."""
    provider = classify_host_provider(host, host_type=host_type)
    return provider.kind, provider.credential_purpose


def register_host_backend(kind: str, backend_factory: type[Any]) -> None:
    """Register a native backend for one canonical host provider."""
    if kind not in HOST_PROVIDERS:
        raise ValueError(f"Cannot register backend for unknown host provider: {kind}")
    existing = _BACKEND_FACTORIES.get(kind)
    if existing is not None and existing is not backend_factory:
        raise ValueError(f"Host backend already registered for provider: {kind}")
    _BACKEND_FACTORIES[kind] = backend_factory


def host_backend_factory(kind: str) -> type[Any]:
    """Return the backend registered for a canonical provider."""
    try:
        return _BACKEND_FACTORIES[kind]
    except KeyError:
        raise RuntimeError(f"No host backend registered for provider: {kind}") from None
