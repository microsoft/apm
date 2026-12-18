"""Org policy ``mcp.trust_transitive``: transitive MCP servers need ``mcp.allow``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from .attribution import RuleHit, allow_hit, value_hit
from .models import CheckResult, PolicySubject

if TYPE_CHECKING:
    from ..integration.mcp_config_view import CurrentMcpConfigView
    from .schema import McpPolicy

CHECK_NAME = "mcp-trust-transitive"
_REASON = "transitive server not in mcp.allow (mcp.trust_transitive: false)"


def _allow_excludes(name: str):
    """Whether one authored ``mcp.allow`` list, judged alone, rejects server *name*."""
    from .matcher import first_matching_pattern

    return lambda allow: first_matching_pattern(name, allow) is None


def trust_transitive_result(names: Sequence[str], mcp: McpPolicy | None = None) -> CheckResult:
    """The check for transitive servers *names* that ``mcp.allow`` does not list.

    Each server is rejected by the trust switch and, when one is set, by the
    ``mcp.allow`` list: both rules are recorded for attribution (#6000).
    """
    if not names:
        return CheckResult(CHECK_NAME, True, "No transitive MCP server outside mcp.allow")
    from ..security.trust import trust_transitive_summary

    hits: list[RuleHit] = []
    for index, name in enumerate(names):
        hits.append(
            value_hit(index, "mcp.trust_transitive", getattr(mcp, "trust_transitive", None))
        )
        if mcp is not None and mcp.allow is not None:
            hits.append(allow_hit(index, "mcp.allow", _allow_excludes(name)))
    subjects = [PolicySubject(name, _REASON) for name in names]
    return CheckResult(
        name=CHECK_NAME,
        passed=False,
        message=trust_transitive_summary(len(names)),
        details=[f"{s.ref}: {s.reason}" for s in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(hits),
    )


def parked_trust_transitive(
    view: CurrentMcpConfigView, native: Sequence[str] = (), mcp: McpPolicy | None = None
) -> CheckResult | None:
    """Audit: transitive servers withheld under ``mcp.trust_transitive``.

    *view* carries the servers the trust owner parked; *native* names those
    of locked transitive native plugins, which Claude loads itself.
    """
    from ..security.trust import REASON_POLICY_TRANSITIVE

    parked = sorted(
        {
            name
            for name, evidence in view.omissions.items()
            if isinstance(evidence, Mapping) and evidence.get("reason") == REASON_POLICY_TRANSITIVE
        }
        | set(native)
    )
    return trust_transitive_result(parked, mcp) if parked else None
