"""A journey step's oracle set is decided in one place (#5510).

``contracts-tests-journey-oracle-owner``: under ``tests/`` and ``scripts/``,
only ``tests/lifecycle/journeys/effective.py`` reads the ``oracles`` field of a
journey index entry (``x["oracles"]`` or ``x.get("oracles", ...)``). Every
other reader calls ``effective_oracles`` (what the runner checks and credits)
or ``obligation_oracles`` (what the obligation universe holds), so the
generator and the runner cannot disagree on which oracles apply to a step.
``_ALLOWED`` names the reviewed exceptions with their reason.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-journey-oracle-owner"
_OWNER = "tests/lifecycle/journeys/effective.py"
_FIELD = "oracles"
_ALLOWED: dict[str, str] = {
    "tests/quality/test_journey_index.py": (
        "schema check of index.yaml itself: the oracle catalogue and each step's "
        "listed ids must name catalogue oracles"
    ),
}


def _is_field(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == _FIELD


def oracle_field_reads(nodes: Iterable[ast.AST]) -> list[int]:
    """Lines among *nodes* that read the ``oracles`` field by subscript or ``.get``."""
    lines: list[int] = []
    for node in nodes:
        if (isinstance(node, ast.Subscript) and _is_field(node.slice)) or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and _is_field(node.args[0])
        ):
            lines.append(node.lineno)
    return sorted(set(lines))


def _scanned(path: str) -> bool:
    return (
        path.startswith(("tests/", "scripts/"))
        and path.endswith(".py")
        and path != _OWNER
        and path not in _ALLOWED
    )


def _check(provider: FactsProvider) -> Iterable[Violation]:
    findings: list[Violation] = []
    for path in sorted(p for p in provider.inventory if _scanned(p)):
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        index = facts.tree_index
        for line in [] if index is None else oracle_field_reads(index.nodes):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    "reads a journey step's 'oracles' field directly: call "
                    "tests/lifecycle/journeys/effective.py effective_oracles() or "
                    "obligation_oracles() so the generator and the runner agree",
                    line=line,
                )
            )
    findings.extend(
        violation(RULE_ID, path, "_ALLOWED names a file that is gone")
        for path in sorted(_ALLOWED)
        if path not in provider.inventory
    )
    return findings


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Only tests/lifecycle/journeys/effective.py reads a journey step's oracles field; "
        "the obligation generator and the journey runner both derive the step's oracle "
        "set through it.",
        _check,
    ),
)
