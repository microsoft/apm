"""Guard: same-name precedence has one authority (#6693, #6610).

``install/skill_winners.py`` ``PrecedenceIndex.rank`` alone orders packages
that claim the same primitive name (declaration depth, then manifest order,
then key). On the precedence surfaces (install, the same-name winner helpers,
uninstall's re-anchor and survivors, and the drift replay) no other code
rebuilds that order: the literal shapes of a second ranking are refused, and
each precedence caller must read the order through ``PrecedenceIndex`` and
``.rank(``. MCP ownership under ``install/mcp/`` is not package precedence.

A same-name claim is decided by rank, never by which package claimed first: the
claim helpers in ``integration/same_name_winners.py`` never seed a claim with
``claims.setdefault(`` (first-come keeps the path whatever its rank).
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import _facts_for
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_SAME_NAME_PRECEDENCE = "install-deployment-same-name-precedence"
GUARD_SAME_NAME_CLAIM_SEED = "install-deployment-same-name-claim-seed"
_OWNER = "src/apm_cli/install/skill_winners.py"
_SURFACE_PREFIXES = ("src/apm_cli/install/", "src/apm_cli/commands/uninstall/")
_SURFACE_FILES = frozenset({"src/apm_cli/integration/same_name_winners.py", "src/apm_cli/drift.py"})
_NOT_PRECEDENCE = ("src/apm_cli/install/mcp/",)
# The literal shapes of a second same-name ranking.
_NEEDLES = (
    "declared.get(",
    "_UNRANKED",
    "UNRANKED_DEPTH",
    "sorted(enumerate(",
    "min(writers",
    "row.depth if",
)
# Each reads the same-name order from the owner.
_CALLERS = (
    "src/apm_cli/commands/uninstall/local_reanchor_writers.py",
    "src/apm_cli/integration/same_name_winners.py",
)
_CLAIMS_OWNER = "src/apm_cli/integration/same_name_winners.py"
_CLAIM_SEED = "claims.setdefault("


def _on_surface(path: str) -> bool:
    if not path.endswith(".py") or path == _OWNER or path.startswith(_NOT_PRECEDENCE):
        return False
    return path in _SURFACE_FILES or path.startswith(_SURFACE_PREFIXES)


def check_same_name_precedence(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse a second same-name precedence order on the precedence surfaces."""
    rule_id = GUARD_SAME_NAME_PRECEDENCE
    findings: list[Violation] = []
    for path in sorted(p for p in provider.inventory if _on_surface(p)):
        facts, failures = _facts_for(provider, path, rule_id)
        findings.extend(failures)
        if facts is None:
            continue
        lines = getattr(facts, "lines", ())
        findings.extend(
            violation(
                rule_id,
                path,
                f"ranks same-name packages with {needle!r}; read the order from "
                "install.skill_winners PrecedenceIndex.rank",
                line=number,
            )
            for number, line in enumerate(lines, start=1)
            for needle in _NEEDLES
            if needle in line
        )
    for path in _CALLERS:
        facts, failures = _facts_for(provider, path, rule_id)
        findings.extend(failures)
        text = "\n".join(getattr(facts, "lines", ())) if facts is not None else ""
        if facts is not None and not ("PrecedenceIndex" in text and ".rank(" in text):
            findings.append(
                violation(
                    rule_id,
                    path,
                    "a same-name precedence caller must order packages through "
                    "PrecedenceIndex and .rank(",
                )
            )
    return tuple(findings)


def check_same_name_claim_seed(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse a first-come claim seed in the same-name claim helpers."""
    rule_id = GUARD_SAME_NAME_CLAIM_SEED
    facts, failures = _facts_for(provider, _CLAIMS_OWNER, rule_id)
    if failures:
        return tuple(failures)
    return tuple(
        violation(
            rule_id,
            _CLAIMS_OWNER,
            f"seeds a same-name claim with {_CLAIM_SEED!r}, so the first claimant keeps the "
            "path whatever its rank; decide the claim by PrecedenceIndex.rank",
            line=number,
        )
        for number, line in enumerate(getattr(facts, "lines", ()), start=1)
        if _CLAIM_SEED in line
    )
