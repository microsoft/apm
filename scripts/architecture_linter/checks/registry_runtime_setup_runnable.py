"""Runtime setup reports success only when the runtime runs: one probe owner (#6582).

``scripts/runtime/setup-common.sh`` (``require_runnable``) and
``scripts/runtime/setup-common.ps1`` (``Assert-Runnable``) own the decision:
one ``--version`` probe, success printed only on a zero exit, otherwise exit 1
with the caller's remedy. Every per-runtime setup script must ask that owner,
and no other runtime script may define the probe or print its own success.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.lexical_shared import count_contracts, forbid_scan
from scripts.architecture_linter.checks.registry_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_RUNTIME_SETUP_RUNNABLE = "registry_delegation.runtime_setup_runnable"
GUARD_RUNTIME_SETUP_RUNNABLE = "registry-delegation-runtime-setup-runnable"
_DIR = "scripts/runtime/"
_OWNER_SH = _DIR + "setup-common.sh"
_OWNER_PS1 = _DIR + "setup-common.ps1"
_RUNTIMES = ("codex", "copilot", "gemini", "llm")
_SECOND_DECISION = re.compile(
    r"^\s*(?:require_runnable\s*\(\)|function\s+Assert-Runnable\b)|installed successfully"
)


def _check_runtime_setup_runnable(provider: FactsProvider) -> tuple[Violation, ...]:
    """The common owners decide once; every setup script calls them."""
    rule_id = RULE_RUNTIME_SETUP_RUNNABLE
    inventory = frozenset(provider.inventory)
    findings: list[Violation] = []
    owners = (
        (_OWNER_SH, r"^require_runnable\(\) \{$", 'log_success "$name installed successfully!'),
        (
            _OWNER_PS1,
            r"^function Assert-Runnable \{$",
            'Write-Success "$Name installed successfully!',
        ),
    )
    for path, definition, success in owners:
        findings.extend(
            count_contracts(
                provider,
                inventory,
                rule_id,
                path,
                (("re", definition, 1, "eq"), ("sub", success, 1, "eq")),
                "the runnable probe and its success line must be defined once here",
            )
        )
    for runtime in _RUNTIMES:
        for suffix, call in (
            (".sh", r"^\s+require_runnable\s"),
            (".ps1", r"^\s+Assert-Runnable\s"),
        ):
            findings.extend(
                count_contracts(
                    provider,
                    inventory,
                    rule_id,
                    f"{_DIR}setup-{runtime}{suffix}",
                    (("re", call, 1, "ge"),),
                    "setup must report success only through the shared runnable probe",
                )
            )
    findings.extend(
        forbid_scan(
            provider,
            inventory,
            rule_id,
            tuple(
                path
                for path in provider.inventory
                if path.startswith(_DIR) and path not in (_OWNER_SH, _OWNER_PS1)
            ),
            _SECOND_DECISION,
            "only setup-common decides that a runtime runs and prints its success",
            exempt=False,
        )
    )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_RUNTIME_SETUP_RUNNABLE,
        group=GROUP,
        guard_ids=(GUARD_RUNTIME_SETUP_RUNNABLE,),
        description="Runtime setup success is decided once, by the shared runnable probe.",
        check=_check_runtime_setup_runnable,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
