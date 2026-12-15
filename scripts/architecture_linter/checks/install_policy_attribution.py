"""CI policy attribution is computed by one owner (#6000).

Guard ``install-deployment-policy-violation-attribution``: the
``policy_attribution`` rows of ``apm audit --ci`` JSON are built only by
``policy/attribution.py`` from the rule hits policy checks record and the
evidence the policy merge composes. ``commands/audit.py`` attaches them
through ``attach_policy_attribution`` and its ``enforcement: warn``
downgrade carries each check's ``rule_hits``; no other module writes the
field or reads violation messages to guess an owner.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_policy_shared import (
    _banned,
    _configured,
    _require_all,
    _tree_python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

RULE_POLICY_VIOLATION_ATTRIBUTION = "install-deployment-policy-violation-attribution"

_SRC_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/policy/attribution.py"
_AUDIT = "src/apm_cli/commands/audit.py"

# A code (not comment) write of the JSON field outside the owner.
_FIELD_WRITE = re.compile(r"^(?!\s*#).*[\"']policy_attribution[\"']")

_REQUIRED: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        _OWNER,
        ('entry["policy_attribution"] = attribution_rows(check, origins)',),
        "policy/attribution.py must own the policy_attribution rows",
    ),
    (
        _AUDIT,
        ("attach_policy_attribution(", "rule_hits=check.rule_hits,"),
        "audit --ci must attach attribution through the owner and keep rule hits on warn",
    ),
)


def check_policy_violation_attribution(provider: FactsProvider) -> tuple[Violation, ...]:
    """Attribution rows come from policy/attribution.py alone."""
    rule_id = RULE_POLICY_VIOLATION_ATTRIBUTION
    findings: list[Violation] = []
    for path, needles, message in _REQUIRED:
        lines, failures = _configured(provider, path, rule_id)
        findings.extend(failures)
        if not failures:
            findings.extend(_require_all(rule_id, path, lines, needles, message))
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _SRC_TREE, excluded=(_OWNER,)),
            pattern=_FIELD_WRITE,
            message=(
                "policy_attribution is built only by policy/attribution.py; "
                "record RuleHit evidence on the CheckResult instead"
            ),
            configured=False,
            respect_exempt=True,
        )
    )
    return tuple(findings)
