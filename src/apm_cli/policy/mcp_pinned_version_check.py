"""Org policy ``mcp.require_pinned_version``: root registry MCP servers pin ``version``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .attribution import value_hits
from .models import CheckResult, PolicySubject

if TYPE_CHECKING:
    from .schema import McpPolicy

CHECK_NAME = "mcp-pinned-version"
_UNPINNED_MCP_VERSIONS = frozenset({"", "latest"})
_MCP_VERSION_RANGE_CHARS = frozenset("^~*<>=|,")
_NON_STRING_VERSION = "version is not a string; declare an exact pin in `version:` (e.g. 1.2.0)"


def _is_floating_mcp_version(version: str) -> bool:
    """True when *version* is a floating semver range or wildcard, not an exact pin."""
    if any(ch.isspace() or ch in _MCP_VERSION_RANGE_CHARS for ch in version):
        return True
    core = version[1:] if version[:1] in "vV" and version[1:] else version
    core = core.split("+", 1)[0].split("-", 1)[0]
    return any(seg.lower() == "x" for seg in core.split("."))


def _mcp_unpinned_reason(version: object) -> str | None:
    """Return a violation reason, or None when *version* is an exact pin.

    Non-string YAML values (``false``, ``[]``, ``{}``, numbers) are rejected
    before ``str()``, which would turn them into nonempty text and accept
    them as pins.
    """
    if version is not None and not isinstance(version, str):
        return _NON_STRING_VERSION
    value = str(version if version is not None else "").strip()
    if value.lower() in _UNPINNED_MCP_VERSIONS:
        return (
            "no pinned version; resolves to the registry's latest release "
            "(declare `version:` in apm.yml)"
        )
    if _is_floating_mcp_version(value):
        return f"floating/range version {value!r}; declare an exact pin in `version:` (e.g. 1.2.0)"
    return None


def check_mcp_pinned_version(
    mcp_deps: list,
    policy: McpPolicy,
    *,
    root_declarations: Sequence[Any] | None = None,
) -> CheckResult:
    """Check 10a: registry MCP servers in the root apm.yml pin an exact ``version``.

    Skipped (passes vacuously) when ``mcp.require_pinned_version`` is ``False``,
    the default. Only servers declared in the root apm.yml are judged: the
    consumer cannot edit a transitive package's own manifest, and a
    self-defined server (``registry: false``) has no registry release to pin.
    A pin must be an exact version string (for example ``1.2.0`` or
    ``1.2.0-rc.1``); missing, empty, ``latest``, floating ranges or wildcards,
    and non-string values fail.

    *root_declarations* is every root manifest declaration, including a later
    duplicate the effective server projection dropped (first declaration
    wins). Audit passes that list because its kept-server view is already
    deduplicated. When it is omitted, *mcp_deps* is judged and transitive
    servers (``resolved_by`` set) are skipped.
    """
    if not policy.require_pinned_version:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="MCP version pin not required by policy",
        )

    judged = mcp_deps if root_declarations is None else root_declarations
    violations: dict[str, PolicySubject] = {}
    for server in judged:
        if getattr(server, "registry", None) is False:
            continue
        if root_declarations is None and getattr(server, "resolved_by", None):
            continue
        reason = _mcp_unpinned_reason(getattr(server, "version", None))
        if reason is None:
            continue
        # A later unpinned duplicate replaces a passing earlier one. An
        # earlier failure stays when a later declaration of the same name
        # is a real pin, so any unpinned root declaration fails the check.
        violations[server.name] = PolicySubject(server.name, reason, remedy=None)
    if not violations:
        return CheckResult(
            name=CHECK_NAME,
            passed=True,
            message="All registry MCP servers pin a version",
        )
    subjects = list(violations.values())
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=f"{len(subjects)} registry MCP server(s) do not pin a version",
        details=[f"{subject.ref}: {subject.reason}" for subject in subjects],
        subjects=tuple(subjects),
        rule_hits=value_hits(
            len(subjects), "mcp.require_pinned_version", policy.require_pinned_version
        ),
    )
