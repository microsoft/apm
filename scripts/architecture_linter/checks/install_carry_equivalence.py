"""Guard: carry-equivalence has one owner (#5797).

``integration/primitive_carriers.py`` decides which target primitives carry a
package primitive kind (prompts deploy as commands; a compile-family target
carries instructions). The unsupported-primitive warning reads that decision
from the owner and never re-derives it from the target's declared primitives
or compile family.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import _facts_for
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_CARRY_EQUIVALENCE = "install-deployment-carry-equivalence"
_OWNER = "src/apm_cli/integration/primitive_carriers.py"
_CONSUMER = "src/apm_cli/install/target_warnings.py"
_FUNCTION = "warn_unsupported_primitives"
_FORBIDDEN = {
    "target_supports_primitive": "read primitive support through the carry owner",
    "target_compile_family": "read compile-family carriage through the carry owner",
}


def check_carry_equivalence(provider: FactsProvider) -> tuple[Violation, ...]:
    """The warning calls the carry owner and never re-derives carriage itself."""
    rule_id = GUARD_CARRY_EQUIVALENCE
    findings: list[Violation] = []
    owner, failures = _facts_for(provider, _OWNER, rule_id)
    if failures:
        return tuple(failures)
    if not any(fact.name == "uncarried_primitives" for fact in owner.definitions):
        findings.append(
            violation(rule_id, _OWNER, "the carry owner uncarried_primitives is missing")
        )
    consumer, failures = _facts_for(provider, _CONSUMER, rule_id)
    if failures:
        return tuple(failures)
    calls = [
        (call.qualname.rsplit(".", 1)[-1], call.line)
        for call in consumer.calls
        if call.scope.rsplit(".", 1)[-1] == _FUNCTION
    ]
    if not any(name == "uncarried_primitives" for name, _ in calls):
        findings.append(
            violation(rule_id, _CONSUMER, f"{_FUNCTION} must call uncarried_primitives")
        )
    findings.extend(
        violation(rule_id, _CONSUMER, f"{_FUNCTION} must {_FORBIDDEN[name]}", line=line)
        for name, line in calls
        if name in _FORBIDDEN
    )
    return tuple(findings)
