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
_FORBIDDEN = (
    ("target_supports_primitive(", "read primitive support through the carry owner"),
    ("target_compile_family(", "read compile-family carriage through the carry owner"),
)


def check_carry_equivalence(provider: FactsProvider) -> tuple[Violation, ...]:
    """The warning asks the carry owner which kinds a target cannot carry."""
    rule_id = GUARD_CARRY_EQUIVALENCE
    findings: list[Violation] = []
    owner, failures = _facts_for(provider, _OWNER, rule_id)
    if failures:
        return tuple(failures)
    if not any("def uncarried_primitives(" in line for line in getattr(owner, "lines", ())):
        findings.append(
            violation(rule_id, _OWNER, "the carry owner uncarried_primitives is missing")
        )
    consumer, failures = _facts_for(provider, _CONSUMER, rule_id)
    if failures:
        return tuple(failures)
    lines = tuple(getattr(consumer, "lines", ()))
    if not any("uncarried_primitives(" in line for line in lines):
        findings.append(violation(rule_id, _CONSUMER, "the warning must ask uncarried_primitives"))
    findings.extend(
        violation(rule_id, _CONSUMER, f"the warning must {purpose}", line=index)
        for index, line in enumerate(lines, start=1)
        for needle, purpose in _FORBIDDEN
        if needle in line
    )
    return tuple(findings)
