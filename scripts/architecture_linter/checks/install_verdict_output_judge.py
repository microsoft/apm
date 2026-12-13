"""Guard the one judge of a recorded run's output lines (#4977, W3d A2).

A verified-state record must never be written for a run that printed a warning,
coloured or not. ``install/verdict_write.py`` owns that judgement: it strips
terminal styling (SGR) before it matches a warning line, and refuses a line that
still carries any other escape. The guard is closed-world:

- only :data:`DEFINER` (the patterns) and :data:`OWNER` name the warning and
  live-notice patterns, so no record site keeps a second matcher;
- in the owner, every warning match judges a line bound from the SGR strip,
  never the raw text.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.checks.install_deployment_shared import (
    _SRC_PREFIX,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_VERDICT_OUTPUT_JUDGE = "install-deployment-verdict-output-judge"
OWNER = "src/apm_cli/install/verdict_write.py"
DEFINER = "src/apm_cli/install/verdict_record.py"
PATTERNS = frozenset({"_WARNING_LINE", "_LIVE_NOTICES"})
STRIP = "_SGR"


def _names_a_pattern(root: ast.AST) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(root)
        if (isinstance(node, ast.Attribute) and node.attr in PATTERNS)
        or (isinstance(node, ast.Name) and node.id in PATTERNS)
    ]


def _is_strip(value: ast.AST | None) -> bool:
    """``_SGR.sub(...)``, possibly with trailing string calls (``.strip()``)."""
    while isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        if value.func.attr == "sub" and isinstance(value.func.value, ast.Name):
            return value.func.value.id == STRIP
        value = value.func.value
    return False


def _warning_matches(scope: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(scope)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "match"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_WARNING_LINE"
    ]


def _owner_findings(root: ast.AST) -> list[Violation]:
    findings: list[Violation] = []
    matched = 0
    for function in ast.walk(root):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        stripped = {
            target.id
            for node in ast.walk(function)
            if isinstance(node, ast.Assign) and _is_strip(node.value)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for call in _warning_matches(function):
            matched += 1
            argument = call.args[0] if call.args else None
            if not (isinstance(argument, ast.Name) and argument.id in stripped):
                findings.append(
                    _summary(
                        GUARD_VERDICT_OUTPUT_JUDGE,
                        OWNER,
                        f"line {call.lineno}: {function.name} matches a warning on text not "
                        f"bound from {STRIP}.sub (styling would hide it)",
                    )
                )
    if not matched:
        findings.append(
            _summary(GUARD_VERDICT_OUTPUT_JUDGE, OWNER, "no warning-line judgement found")
        )
    return findings


def check_verdict_output_judge(provider: FactsProvider) -> tuple[Violation, ...]:
    """One owner judges a recorded run's output lines, on styling-stripped text."""
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == DEFINER:
            continue
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        if path == OWNER:
            findings.extend(_owner_findings(index.root))
            continue
        findings.extend(
            _summary(
                GUARD_VERDICT_OUTPUT_JUDGE,
                path,
                f"line {line}: a second output-line matcher; judge lines through {OWNER}",
            )
            for line in _names_a_pattern(index.root)
        )
    return tuple(findings)
