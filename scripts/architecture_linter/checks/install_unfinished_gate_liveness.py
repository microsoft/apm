"""Guard: a reader gate on a crash record first asks whether its install still runs (#6383).

A crash record (the manifest record ``apm install <package>`` keeps until its
lockfile commits) is also on disk while that install is alive, held at its
commit point. A gate that stops a reader on the record must not stop it then:
the one answer to "is the install that owns this record still alive" is
``install/locking.py::record_owner_alive`` (a non-blocking try of that record's
own owner lock, never the lifecycle locks shared across projects). Closed world:
every function under ``src/apm_cli`` that calls a gate-advice function in
:data:`GATE_ADVICE` must also call that owner. Readers reach both through
``install/unfinished_install.py::unfinished_install_advice``.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _SRC_PREFIX,
    _facts_for,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_UNFINISHED_GATE_LIVENESS = "install-deployment-unfinished-gate-liveness"
# The functions whose advice stops a reader on an unfinished install's record.
GATE_ADVICE = frozenset({"unfinished_manifest_advice", "unfinished_deploy"})
_LIVENESS_OWNER = "record_owner_alive"


def _callee(qualname: str) -> str:
    return qualname.rsplit(".", 1)[-1]


def check_unfinished_gate_liveness(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every caller of a gate-advice function also asks the lifecycle lock owner."""
    rule_id = GUARD_UNFINISHED_GATE_LIVENESS
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        facts, failures = _facts_for(provider, path, rule_id)
        if failures:
            findings.extend(failures)
            continue
        if not any(name in line for line in facts.lines for name in GATE_ADVICE):
            continue
        gates: dict[str, int] = {}
        owners: set[str] = set()
        for call in facts.calls:
            callee = _callee(call.qualname)
            if callee in GATE_ADVICE:
                gates.setdefault(call.scope, call.line)
            elif callee == _LIVENESS_OWNER:
                owners.add(call.scope)
        findings.extend(
            violation(
                rule_id,
                path,
                f"{scope or '<module>'} calls a gate-advice function but never "
                f"{_LIVENESS_OWNER}: a running install's record would stop readers",
                line=line,
            )
            for scope, line in sorted(gates.items())
            if scope not in owners
        )
    return tuple(findings)
