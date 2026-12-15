"""JSON error messages never repeat exception text (#2070).

``core/json_envelope.py`` (owner ``console-construction``) owns how a handled
``--format json`` failure names its exception: ``source_free_message`` gives
the exception class and, when known, file name and line, never the exception
text, which can quote manifest content (MCP environment values) or URLs. This
guard pins the owner and closes the world of envelope builders (``error_entry``,
``refusal_report``, ``report``, ``build_*_report``) and of a stored ``.refusal``:
inside an ``except ... as name`` handler, none may receive ``name`` interpolated
in an f-string, ``str(name)``/``repr(name)``, or a text attribute of ``name``
(``format_message()``, ``args``, ``message``), directly or through a local
assigned from one (``msg = str(name)``); nor may such a handler call
``name.show()`` aimed at stdout, which prints the exception's own text into the
document's stream. A plain ``show()`` writes stderr, where diagnostics belong.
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
_BUILDERS = frozenset({"error_entry", "refusal_report", "report"})
# Exception attributes that carry its free text (a structured field such as a
# sanitized ``public`` message or a ``code`` is not text).
_TEXT_ATTRIBUTES = frozenset(
    {
        "format_message",
        "message",
        "args",
        "msg",
        "strerror",
        "stderr",
        "output",
        "__str__",
        "__repr__",
    }
)


def _mentions(node: ast.AST, name: str, index) -> bool:
    return any(isinstance(item, ast.Name) and item.id == name for item in index.walk(node))


def _is_builder(call: ast.Call) -> bool:
    callee = ast.unparse(call.func).rsplit(".", 1)[-1]
    return callee in _BUILDERS or (callee.startswith("build_") and callee.endswith("_report"))


def _echoes_exception(argument: ast.AST, name: str, index) -> bool:
    """An f-string of *name*, ``str``/``repr`` of it, or one of its text attributes."""
    for item in index.walk(argument):
        if isinstance(item, ast.FormattedValue) and _mentions(item.value, name, index):
            return True
        if (
            isinstance(item, ast.Attribute)
            and item.attr in _TEXT_ATTRIBUTES
            and isinstance(item.value, ast.Name)
            and item.value.id == name
        ):
            return True
        if (
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id in ("str", "repr")
            and any(_mentions(arg, name, index) for arg in item.args)
        ):
            return True
    return False


def _is_stdout(node: ast.AST | None) -> bool:
    """``sys.stdout`` or ``click.get_text_stream("stdout")``: the JSON document's stream."""
    if isinstance(node, ast.Attribute):
        return node.attr == "stdout" and isinstance(node.value, ast.Name) and node.value.id == "sys"
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get_text_stream"
        and any(isinstance(arg, ast.Constant) and arg.value == "stdout" for arg in node.args)
    )


def _shows(node: ast.AST, name: str) -> bool:
    """``name.show(file=<stdout>)``: click prints the exception's own text where the
    JSON document goes. A plain ``show()`` writes stderr, where diagnostics belong."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "show"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == name
    ):
        return False
    target = node.args[0] if node.args else None
    for keyword in node.keywords:
        if keyword.arg == "file":
            target = keyword.value
    return _is_stdout(target)


def _laundered(handler: ast.ExceptHandler, index) -> set[str]:
    """Locals in *handler* holding exception text (``msg = str(exc)``), transitively."""
    tainted: set[str] = set()
    assigns = [
        node
        for stmt in handler.body
        for node in index.walk(stmt)
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None
    ]
    changed = True
    while changed:
        changed = False
        for node in assigns:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)} - tainted
            if names and (
                _echoes_exception(node.value, handler.name, index)
                or any(_mentions(node.value, name, index) for name in tainted)
            ):
                tainted |= names
                changed = True
    return tainted


def _handler_findings(index, path: str, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    for handler in index.nodes:
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        laundered = _laundered(handler, index)
        findings.extend(
            violation(
                rule_id,
                path,
                f"{handler.name}.show() prints the raw exception text to stdout; print "
                f"{_OWNER_FUNCTION}(prefix, {handler.name}) from core/json_envelope.py",
                line=node.lineno,
            )
            for stmt in handler.body
            for node in index.walk(stmt)
            if _shows(node, handler.name)
        )
        for stmt in handler.body:
            for node in index.walk(stmt):
                if isinstance(node, ast.Call) and _is_builder(node):
                    arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
                elif isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Attribute) and target.attr == "refusal"
                    for target in node.targets
                ):
                    arguments = [node.value]
                else:
                    continue
                if any(
                    _echoes_exception(argument, handler.name, index)
                    or any(_mentions(argument, name, index) for name in laundered)
                    for argument in arguments
                ):
                    findings.append(
                        violation(
                            rule_id,
                            path,
                            "a JSON error document must not repeat exception text; "
                            f"use {_OWNER_FUNCTION}(prefix, {handler.name}) from "
                            "core/json_envelope.py",
                            line=node.lineno,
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
            isinstance(node, ast.Call) and _is_builder(node) for node in index.nodes
        ):
            if index is None or "refusal" not in {
                node.attr for node in index.nodes if isinstance(node, ast.Attribute)
            }:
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
