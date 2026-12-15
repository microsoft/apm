"""JSON error messages never repeat exception text (#2070).

``core/json_envelope.py`` (owner ``console-construction``) owns how a handled
``--format json`` failure names its exception: ``source_free_message`` gives
the exception class and, when known, file name and line, never the exception
text, which can quote manifest content (MCP environment values) or URLs. This
guard pins the owner and closes the world of ``error_entry`` callers: inside an
``except ... as name`` handler, no ``error_entry`` argument may interpolate
``name`` in an f-string or pass ``str(name)``.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_JSON_ERROR_MESSAGES = "registry_delegation.json_error_source_free"
GUARD_JSON_ERROR_MESSAGES = "registry-delegation-json-error-source-free"
_OWNER = "src/apm_cli/core/json_envelope.py"
_OWNER_FUNCTION = "source_free_message"
_SRC = "src/apm_cli/"


def _mentions(node: ast.AST, name: str, index) -> bool:
    return any(isinstance(item, ast.Name) and item.id == name for item in index.walk(node))


def _echoes_exception(argument: ast.AST, name: str, index) -> bool:
    """An f-string interpolating *name*, or ``str(name)``, anywhere in *argument*."""
    for item in index.walk(argument):
        if isinstance(item, ast.FormattedValue) and _mentions(item.value, name, index):
            return True
        if (
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id == "str"
            and any(_mentions(arg, name, index) for arg in item.args)
        ):
            return True
    return False


def _handler_findings(index, path: str, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    for handler in index.nodes:
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        for stmt in handler.body:
            for call in index.walk(stmt):
                if not isinstance(call, ast.Call):
                    continue
                callee = ast.unparse(call.func)
                if callee.rsplit(".", 1)[-1] != "error_entry":
                    continue
                arguments = [*call.args, *(keyword.value for keyword in call.keywords)]
                if any(_echoes_exception(argument, handler.name, index) for argument in arguments):
                    findings.append(
                        violation(
                            rule_id,
                            path,
                            "a JSON error_entry must not repeat exception text; "
                            f"use {_OWNER_FUNCTION}(prefix, {handler.name}) from "
                            "core/json_envelope.py",
                            line=call.lineno,
                        )
                    )
    return findings


def check_json_error_messages(provider: FactsProvider) -> Iterable[Violation]:
    """JSON errors name exceptions only through the source-free owner."""
    rule_id = RULE_JSON_ERROR_MESSAGES
    findings: list[Violation] = []
    owner, failures = checked_facts(provider, _OWNER, rule_id, require_python=True)
    findings.extend(failures)
    if owner is not None and not any(d.name == _OWNER_FUNCTION for d in owner.definitions):
        findings.append(violation(rule_id, _OWNER, f"{_OWNER_FUNCTION} must exist"))
    for path in _python_paths(provider, under=_SRC):
        facts, path_failures = checked_facts(provider, path, rule_id, require_python=True)
        if path_failures:
            findings.extend(path_failures)
            continue
        index = facts.tree_index
        if index is None or not any(
            isinstance(node, ast.Call) and ast.unparse(node.func).endswith("error_entry")
            for node in index.nodes
        ):
            continue
        findings.extend(_handler_findings(index, path, rule_id))
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_JSON_ERROR_MESSAGES,
        group=GROUP,
        guard_ids=(GUARD_JSON_ERROR_MESSAGES,),
        description="JSON error messages name exceptions via core/json_envelope.source_free_message.",
        check=check_json_error_messages,
    ),
)
