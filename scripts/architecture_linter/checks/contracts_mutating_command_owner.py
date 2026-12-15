"""Whether an APM command may write is decided in one place (#5510 wave 2).

``contracts-tests-mutating-command-owner``: under ``tests/`` and ``scripts/``,
only ``tests/lifecycle/oracles.py`` reads ``MUTATING_COMMANDS``. Every other
reader calls ``oracles.mutates(args)``: ``operation_for`` (the I-laws), the
journey runner (``JourneyRun._checked``) and the journey oracle predicate
(``effective.mutating_step``, which applies O6 and O9), so the three cannot
disagree on which steps mutate.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-mutating-command-owner"
_OWNER = "tests/lifecycle/oracles.py"
_NAME = "MUTATING_COMMANDS"


def mutating_set_reads(nodes: Iterable[ast.AST]) -> list[int]:
    """Lines among *nodes* that name ``MUTATING_COMMANDS`` (a name, attribute or import)."""
    lines: list[int] = []
    for node in nodes:
        if (
            (isinstance(node, ast.Name) and node.id == _NAME)
            or (isinstance(node, ast.Attribute) and node.attr == _NAME)
            or (
                isinstance(node, ast.ImportFrom)
                and any(alias.name == _NAME for alias in node.names)
            )
        ):
            lines.append(node.lineno)
    return sorted(set(lines))


def _scanned(path: str) -> bool:
    return path.startswith(("tests/", "scripts/")) and path.endswith(".py") and path != _OWNER


def _check(provider: FactsProvider) -> Iterable[Violation]:
    findings: list[Violation] = []
    for path in sorted(p for p in provider.inventory if _scanned(p)):
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        index = facts.tree_index
        for line in [] if index is None else mutating_set_reads(index.nodes):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    "reads MUTATING_COMMANDS directly: call tests/lifecycle/oracles.py "
                    "mutates(args) so operation_for, the journey runner and the O6/O9 "
                    "predicate agree on which commands write",
                    line=line,
                )
            )
    return findings


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Only tests/lifecycle/oracles.py reads MUTATING_COMMANDS; operation_for, the "
        "journey runner and the journey O6/O9 predicate ask oracles.mutates.",
        _check,
    ),
)
