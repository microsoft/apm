"""Closed-world readers of personal skill state (``personal-skill-selection``, #5757).

Personal selections (``apm_cli/personal``) and the checkout record they write
are private to one developer and one checkout. CI, ``apm install``,
``apm audit`` and ``apm pack`` must never depend on them. This rule keeps
the static shape that promise depends on: only ``apm profile``
(``commands/profile.py``), the ``apm list`` personal layer
(``lens/personal_layer.py``), the audit scanner's exclusion of exactly the
recorded personal copies (``security/file_scanner.py``, #6490) and the
``personal`` package itself import ``apm_cli.personal``, and only
``lens/inventory.py`` imports the personal layer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "registry_delegation.personal_state_readers"
_SRC = "src/apm_cli/"
_PACKAGE = "src/apm_cli/personal/"
_PERSONAL_READERS = frozenset(
    {
        "src/apm_cli/commands/profile.py",
        "src/apm_cli/lens/personal_layer.py",
        # Only to leave this checkout's personal copies out of audit (#6490).
        "src/apm_cli/security/file_scanner.py",
    }
)
_LAYER_READERS = frozenset({"src/apm_cli/lens/inventory.py"})

_PERSONAL_IMPORT = re.compile(
    r"^\s*(?:from\s+(?:apm_cli\.personal\b|\.+personal\b)|import\s+apm_cli\.personal\b)"
    r"|\bimport_module\(\s*[\"']apm_cli\.personal"
)
_LAYER_IMPORT = re.compile(
    r"^\s*(?:from\s+(?:apm_cli\.lens\.personal_layer\b|\.+(?:lens\.)?personal_layer\b)"
    r"|import\s+apm_cli\.lens\.personal_layer\b)"
)


def _hits(lines: Iterable[str], pattern: re.Pattern[str]) -> list[int]:
    return [number for number, line in enumerate(lines, start=1) if pattern.search(line)]


def _check_personal_state_readers(provider: FactsProvider) -> Iterable[Violation]:
    """Only the allowlisted modules read personal skill state."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        if path.startswith(_PACKAGE):
            continue
        facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        if path not in _PERSONAL_READERS:
            findings.extend(
                violation(
                    _RULE_ID,
                    path,
                    "personal skill state is private to one checkout: only apm profile and "
                    "the apm list personal layer import apm_cli.personal",
                    line=line,
                )
                for line in _hits(facts.lines, _PERSONAL_IMPORT)
            )
        if path not in _LAYER_READERS:
            findings.extend(
                violation(
                    _RULE_ID,
                    path,
                    "only lens/inventory.py (apm list) reads the personal layer",
                    line=line,
                )
                for line in _hits(facts.lines, _LAYER_IMPORT)
            )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(
            "registry-delegation-personal-state-readers",
            "registry-delegation-personal-state-readers-audit",
        ),
        description=(
            "Personal skill state is read only by apm profile and the apm list personal "
            "layer; install, audit, pack and CI never import it."
        ),
        check=_check_personal_state_readers,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
