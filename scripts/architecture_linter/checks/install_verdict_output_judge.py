"""Guard the one judge of a recorded run's output lines (#4977, W3d A2).

A verified-state record must never be written for a run that printed a warning,
coloured or not. ``install/verdict_write.py`` owns that judgement: it strips
terminal styling (SGR) before it matches a warning line, and refuses a line that
still carries any other escape. The guard is closed-world:

- only :data:`OWNER` names the warning and live-notice patterns; :data:`DEFINER`
  only defines them (its two module-level assignments), so no record site keeps
  a second matcher;
- in the owner, every binding of the name a warning match judges is an SGR
  strip, so no rebinding (``line = raw``) can reach the match.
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


def _target_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
        elements = target.elts if not isinstance(target, ast.Starred) else [target.value]
        return [name for element in elements for name in _target_names(element)]
    return []


def _bindings(function: ast.AST) -> dict[str, list[ast.AST | None]]:
    """name -> the value of each binding in *function*; ``None`` for a binding
    that is never a strip (a parameter, a loop or ``with`` target, an import)."""
    found: dict[str, list[ast.AST | None]] = {}

    def bind(names: list[str], value: ast.AST | None) -> None:
        for name in names:
            found.setdefault(name, []).append(value)

    arguments = function.args  # type: ignore[attr-defined]
    for argument in (
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *(a for a in (arguments.vararg, arguments.kwarg) if a is not None),
    ):
        bind([argument.arg], None)
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(_target_names(target), node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            bind(_target_names(node.target), node.value)
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)):
            bind(_target_names(node.target), None)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bind(_target_names(item.optional_vars), None)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bind([node.name], None)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bind([(a.asname or a.name).split(".")[0] for a in node.names], None)
    return found


def _definer_findings(root: ast.AST) -> list[Violation]:
    """The definer may only define the patterns, never match with them (Gate D T4)."""
    definitions = {
        id(target)
        for node in getattr(root, "body", ())
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and target.id in PATTERNS
    }
    return [
        _summary(
            GUARD_VERDICT_OUTPUT_JUDGE,
            DEFINER,
            f"line {node.lineno}: a second output-line matcher; judge lines through {OWNER}",
        )
        for node in ast.walk(root)
        if (isinstance(node, ast.Name) and node.id in PATTERNS and id(node) not in definitions)
        or (isinstance(node, ast.Attribute) and node.attr in PATTERNS)
    ]


def _owner_findings(root: ast.AST) -> list[Violation]:
    findings: list[Violation] = []
    matched = 0
    for function in ast.walk(root):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        bindings = _bindings(function)
        for call in _warning_matches(function):
            matched += 1
            argument = call.args[0] if call.args else None
            # Every binding of the matched name strips first (Gate D T3): a rebinding
            # anywhere in the function (`line = raw`) could be the one that reaches it.
            values = bindings.get(argument.id, []) if isinstance(argument, ast.Name) else []
            if not values or not all(_is_strip(value) for value in values):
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
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        if path == DEFINER:
            findings.extend(_definer_findings(index.root))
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
