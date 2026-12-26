"""Org policy ``mcp.registry.allow``: which MCP registries a registry server may come from.

The registry a server resolves against is chosen in one order everywhere
(:func:`~apm_cli.registry.client.resolve_mcp_registry_url`): the dependency's
own ``registry:`` URL, then ``MCP_REGISTRY_URL``, then
``apm config set mcp-registry-url``, then the built-in public registry. This
rule judges that resolved registry, whichever layer supplied it.

Entries match by exact equality of canonical base URLs: scheme and host
lowercased, the scheme's default port dropped, no trailing slash. The path is
compared as written. An empty list denies every registry; a missing key is no
opinion. Self-defined servers (``registry: false``) are judged only by
``mcp.self_defined``.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from ..core.remediation import MCP_REGISTRY_UNRECORDED
from .attribution import allow_hit
from .models import CheckResult, PolicySubject

if TYPE_CHECKING:
    from .schema import McpPolicy

CHECK_NAME = "mcp-registry"
_RULE = "mcp.registry.allow"


def registry_url_problem(value: object) -> str | None:
    """Why *value* cannot be an ``mcp.registry.allow`` entry, or ``None`` when it can.

    The reason never quotes *value*: a rejected entry may hold a credential.
    """
    if not isinstance(value, str) or not value.strip():
        return "is not a registry URL"
    try:
        parsed = urlparse(value.strip())
        hostname = parsed.hostname
        parsed.port  # noqa: B018 - raises ValueError on a malformed port
    except (TypeError, ValueError):
        return "is not a valid URL"
    if parsed.scheme.lower() not in {"http", "https"} or not hostname:
        return "must be an http or https URL with a host"
    if parsed.username is not None or parsed.password is not None:
        return "must not contain credentials"
    if parsed.query or parsed.fragment:
        return "must be a base URL without a query or fragment"
    return None


def canonical_registry_url(url: str) -> str | None:
    """The canonical base URL a registry is compared by; ``None`` when *url* is not one."""
    if registry_url_problem(url) is not None:
        return None
    from ..registry.client import normalize_mcp_registry_url

    return normalize_mcp_registry_url(url.strip())


def resolved_registry(server: object) -> tuple[str, str] | None:
    """``(canonical URL, source)`` the registry *server* resolves against.

    ``None`` for a self-defined server, which no registry serves.
    """
    declared = getattr(server, "registry", None)
    if declared is False:
        return None
    from ..registry.client import normalize_mcp_registry_url, resolve_mcp_registry_url

    url, source = resolve_mcp_registry_url(declared if isinstance(declared, str) else None)
    return normalize_mcp_registry_url(_without_secrets(url)), source


def _without_secrets(url: str) -> str:
    """*url* without userinfo, query or fragment: the part a registry is identified by.

    A token in a registry URL must neither decide a match nor reach the lockfile.
    """
    from ..utils.credential_rendering import strip_url_userinfo_for_storage

    return strip_url_userinfo_for_storage(url.strip()).partition("#")[0].partition("?")[0]


def registries_by_server(mcp_deps: Sequence[object]) -> dict[str, str]:
    """``{server name: canonical registry URL}`` for the registry servers in *mcp_deps*.

    Self-defined servers are left out; the first declaration of a name wins, as
    it does for the server itself.
    """
    registries: dict[str, str] = {}
    seen: set[str] = set()
    for server in mcp_deps:
        name = getattr(server, "name", None)
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        resolved = resolved_registry(server)
        if resolved is not None:
            registries[name] = resolved[0]
    return registries


def installed_registries(
    mcp_deps: Sequence[object], installed: Collection[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The registry behind each ``(runtime, server name)`` an install wrote or found matching.

    ``record_mcp_registries`` turns these into the lockfile's ``mcp_registries`` rows.
    A server the install left out is not resolved.
    """
    names = {name for _runtime, name in installed}
    registries = registries_by_server(
        [server for server in mcp_deps if getattr(server, "name", None) in names]
    )
    return {target: registries[target[1]] for target in installed if target[1] in registries}


def unrecorded_servers(mcp_deps: Sequence[object], evidence: Mapping[str, str]) -> list[str]:
    """The registry servers in *mcp_deps* that have no row in *evidence*, by name."""
    return sorted(
        {
            server.name
            for server in mcp_deps
            if getattr(server, "registry", None) is not False and server.name not in evidence
        }
    )


def mcp_registry_checks(
    mcp_deps: Sequence[object], policy: McpPolicy, evidence: Mapping[str, str] | None
) -> list[CheckResult]:
    """The registry check, or nothing when the policy does not set ``mcp.registry.allow``.

    A policy without the key reports exactly the checks it reported before.
    """
    if policy.registry.allow is None:
        return []
    return [check_mcp_registry_allow(mcp_deps, policy, evidence=evidence)]


_SOURCE_LABELS = {
    "explicit": "from its registry: URL",
    "env": "from MCP_REGISTRY_URL",
    "config": "from the mcp-registry-url setting",
    "default": "the default registry",
    "lockfile": "recorded in apm.lock.yaml",
}


def _violation_message(disallowed: int, unrecorded: int) -> str:
    """Name a server without evidence apart from one whose registry is not allowed."""
    parts = []
    if disallowed:
        parts.append(f"{disallowed} MCP server(s) from a registry the policy does not allow")
    if unrecorded:
        parts.append(f"{unrecorded} MCP server(s) with no recorded registry")
    return ", ".join(parts)


def check_mcp_registry_allow(
    mcp_deps: Sequence[object],
    policy: McpPolicy,
    *,
    evidence: Mapping[str, str] | None = None,
) -> CheckResult:
    """Check: every registry MCP server resolves against an allowed registry.

    Install judges the registry each server resolves against now. Audit passes
    the lockfile's ``mcp_registries`` as *evidence* and judges the registry
    each server was installed from; a server with no recorded registry fails,
    since nothing shows where it came from. Audit never reads this shell's
    registry settings.
    """
    allowed = policy.registry.allow
    if allowed is None:
        return CheckResult(CHECK_NAME, True, "No MCP registry restrictions configured")
    from ..registry.client import redact_mcp_registry_url

    allowed_label = f"[{', '.join(allowed)}]" if allowed else "[] (no registry allowed)"
    subjects: list[PolicySubject] = []
    hits = []
    unrecorded = 0
    seen: set[str] = set()
    for server in mcp_deps:
        name = getattr(server, "name", None)
        if not name or name in seen:
            continue
        seen.add(name)
        if getattr(server, "registry", None) is False:
            continue
        if evidence is not None:
            recorded = evidence.get(name)
            if recorded is None:
                unrecorded += 1
                hits.append(allow_hit(len(subjects), _RULE, lambda _allow: True))
                subjects.append(
                    PolicySubject(
                        name,
                        f"no registry recorded in apm.lock.yaml; {MCP_REGISTRY_UNRECORDED.clause()}",
                        remedy=None,
                    )
                )
                continue
            url, source = recorded, "lockfile"
        else:
            url, source = resolved_registry(server)
        if url in allowed:
            continue
        excludes = lambda allow, u=url: u not in allow  # noqa: E731
        hits.append(allow_hit(len(subjects), _RULE, excludes))
        subjects.append(
            PolicySubject(
                name,
                f"registry '{redact_mcp_registry_url(url)}' ({_SOURCE_LABELS.get(source, source)}) "
                f"not in allowed {allowed_label}",
                remedy=None,
            )
        )
    if not subjects:
        return CheckResult(
            CHECK_NAME, True, "All registry MCP servers come from allowed registries"
        )
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=_violation_message(len(subjects) - unrecorded, unrecorded),
        details=[f"{s.ref}: {s.reason}" for s in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(hits),
    )
