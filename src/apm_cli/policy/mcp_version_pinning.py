"""Org policy ``mcp.require_pinned_version``: root registry MCP servers name an exact version.

Only servers the root ``apm.yml`` declares are judged: a server a dependency
brings in is not the consumer's to pin, and a self-defined server
(``registry: false``) has no registry version. An exact version is a full
semver ``MAJOR.MINOR.PATCH`` with optional pre-release and build parts.
Anything that can move is a violation: no version, an empty one, ``latest``,
a range (``^``, ``~``, ``>=``, ``||``, ...) or a wildcard (``x``, ``*``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from .attribution import value_hits
from .models import CheckResult, PolicySubject

if TYPE_CHECKING:
    from .schema import McpPolicy

CHECK_NAME = "mcp-pinned-version"
_RULE = "mcp.require_pinned_version"
_WILDCARD = re.compile(r"(^|[.\s])[xX*](?=$|[.\s])")
_RANGE = re.compile(r"[\^~<>=|]|\s-\s")
_FIX = "declare an exact version such as 1.2.3"


def unpinned_reason(version: object) -> str | None:
    """Why *version* does not pin one server release, or ``None`` when it is exact."""
    from ..marketplace.semver import parse_semver

    if version is None:
        return f"no version ({_FIX})"
    text = str(version).strip()
    if not text:
        return f"empty version ({_FIX})"
    if parse_semver(text) is not None:  # the one exact-version parser (SemVer 2.0.0)
        return None
    if text.lower() == "latest":
        return f"'latest' moves ({_FIX})"
    if _WILDCARD.search(text):
        return f"wildcard version '{text}' ({_FIX})"
    if _RANGE.search(text):
        return f"version range '{text}' ({_FIX})"
    return f"'{text}' is not an exact version ({_FIX})"


def _is_root_registry_server(server: object) -> bool:
    return getattr(server, "registry", None) is not False and not getattr(
        server, "resolved_by", None
    )


def check_mcp_pinned_version(mcp_deps: Sequence[object], policy: McpPolicy) -> CheckResult:
    """Check: every root-declared registry MCP server names an exact version.

    *mcp_deps* are the root manifest's own declarations, every one of them:
    a deployment view that deduplicates names or adds bundle servers is not
    what the author pinned.
    """
    if not policy.require_pinned_version:
        return CheckResult(CHECK_NAME, True, "Pinned MCP server version requirement disabled")
    subjects = list(
        dict.fromkeys(
            PolicySubject(server.name, reason)
            for server in mcp_deps
            if _is_root_registry_server(server)
            and (reason := unpinned_reason(getattr(server, "version", None))) is not None
        )
    )
    if not subjects:
        return CheckResult(CHECK_NAME, True, "All registry MCP servers pin an exact version")
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=f"{len(subjects)} registry MCP server(s) without an exact version",
        details=[f"{s.ref}: {s.reason}" for s in subjects],
        subjects=tuple(subjects),
        rule_hits=value_hits(len(subjects), _RULE, True),
    )
