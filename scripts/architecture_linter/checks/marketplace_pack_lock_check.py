"""Keep the pack catalog-to-lockfile commit check in ``marketplace/lock_check.py``.

``apm pack`` compares each resolved remote Git catalog commit with the one
``apm.lock.yaml`` row for the same host, repository and subdirectory (#5763).
The owner decides each entry's status and which entries ``--strict-lock``
refuses; ``MarketplaceProducer.prepare`` is the single caller and
``validate_strict_lock`` the single refusal, so no second comparison can drift.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.marketplace_integration_shared import (
    GROUP,
    _count_checks,
    _forbid_scan,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "marketplace-integrations-pack-lock-check"
_OWNER = "src/apm_cli/marketplace/lock_check.py"
_CALLER = "src/apm_cli/core/build_orchestrator.py"
_CALL = re.compile(r"\bcheck_catalog_against_lock\(")


def _check(provider: FactsProvider) -> tuple[Violation, ...]:
    inv = frozenset(provider.inventory)
    findings: list[Violation] = []
    findings.extend(
        _count_checks(
            provider,
            inv,
            RULE_ID,
            _OWNER,
            (
                ("re", r"^def check_catalog_against_lock\(", 1, "eq"),
                ("re", r"^class LockCheckReport\b", 1, "eq"),
                ("re", r"^    def strict_failure\(", 1, "eq"),
            ),
            "the catalog lock comparison and its strict verdict must stay in the owner",
        )
    )
    findings.extend(
        _count_checks(
            provider,
            inv,
            RULE_ID,
            _CALLER,
            (
                ("sub", "check_catalog_against_lock(", 1, "eq"),
                ("sub", "raise LockCommitCheckError(plan.lock_check)", 1, "eq"),
            ),
            "the marketplace producer must check every prepared plan and refuse "
            "--strict-lock failures before any write",
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inv,
            RULE_ID,
            _src_python(provider, exclude={_OWNER, _CALLER}),
            _CALL,
            "only MarketplaceProducer.prepare may run the pack catalog lock check",
            exempt=True,
        )
    )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(RULE_ID,),
        description="apm pack compares catalog commits with apm.lock.yaml through "
        "marketplace/lock_check.py.",
        check=_check,
    ),
)

__all__ = ["RULES"]
