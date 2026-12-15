"""Org policy ``mcp.require_pinned_version``: root registry MCP servers name an exact version.

Only servers the root ``apm.yml`` declares are judged: a server a dependency
brings in is not the consumer's to pin, and a self-defined server
(``registry: false``) has no registry version. An exact version is a full
semver ``MAJOR.MINOR.PATCH`` (one leading ``v`` allowed) with optional pre-release
and build parts.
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
    if not isinstance(version, str):  # YAML false, [], {}, numbers: never a pin
        return f"version is not a string ({_FIX})"
    text = version.strip()
    if not text:
        return f"empty version ({_FIX})"
    # The one exact-version parser (SemVer 2.0.0); a single leading 'v' is a tag
    # spelling of the same release.
    if parse_semver(text[1:] if text[:1] in "vV" else text) is not None:
        return None
    if text.lower() == "latest":
        return f"'latest' moves ({_FIX})"
    if _WILDCARD.search(text):
        return f"wildcard version '{text}' ({_FIX})"
    if _RANGE.search(text):
        return f"version range '{text}' ({_FIX})"
    return f"'{text}' is not an exact version ({_FIX})"


class McpPolicySubjects(list):
    """The merged MCP servers an install gate judges, still a list, carrying the root
    declarations the pin rule judges (*roots*, from :func:`root_mcp_policy_inputs`)."""

    def __init__(self, merged, roots) -> None:
        super().__init__(merged)
        self.roots = list(roots)

    def narrowed(self, merged) -> McpPolicySubjects:
        """These roots with a narrower merged set (the servers a runtime writes)."""
        return McpPolicySubjects(merged, self.roots)


def mcp_policy_subjects(merged, apm_package, **branch) -> McpPolicySubjects:
    """*merged* with the root declarations :func:`root_mcp_policy_inputs` decides."""
    return McpPolicySubjects(merged, root_mcp_policy_inputs(apm_package, **branch))


def bundle_mcp_policy_subjects(servers) -> McpPolicySubjects:
    """A local bundle's MCP servers are the declarations it ships: its own roots."""
    shipped = list(servers)
    return McpPolicySubjects(shipped, shipped)


def pin_roots(mcp_deps) -> list | None:
    """The root declarations an MCP policy input carries; ``None`` when no MCP set is judged.

    A plain list is refused: the pin rule would otherwise judge a merged,
    runtime-filtered set, and a root server left out of it would escape (#6590).
    """
    if mcp_deps is None:
        return None
    if not isinstance(mcp_deps, McpPolicySubjects):
        raise TypeError(
            f"MCP policy input must be McpPolicySubjects, not {type(mcp_deps).__name__}"
        )
    return mcp_deps.roots


def root_mcp_policy_inputs(apm_package, *, adding=None, adding_dev=False, brought=None) -> list:
    """The one decision on which root-manifest MCP servers an install or audit judges.

    ``apm install --mcp`` judges, before it writes, the declarations of the server
    it is *adding* as the manifest will hold them: the new entry, plus every
    same-name production and dev declaration except the one the write replaces
    (the first in the section it writes, dev when *adding_dev*). A named install
    judges the root servers its packages also declare (*brought*, #5555); every
    other install and audit judges every root declaration, production and dev.
    """
    if apm_package is None:
        return [] if adding is None else [adding]
    if adding is not None:
        prod = list(apm_package.get_mcp_dependencies())
        dev = list(apm_package.get_dev_mcp_dependencies())
        written, other = (dev, prod) if adding_dev else (prod, dev)
        kept = [s for s in written if s.name == adding.name][1:]
        return [adding, *kept, *(s for s in other if s.name == adding.name)]
    declared = list(apm_package.get_all_mcp_dependencies())  # production and dev
    return declared if brought is None else [s for s in declared if s.name in brought]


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
            # No apm.yml edit hint: the reason names the fix (an exact version), and
            # PolicyRemedy.PIN would suggest a range, tag or SHA, which this rule refuses.
            PolicySubject(server.name, reason, remedy=None)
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
