"""One rule decides whether an MCP server table is an object (#5653).

``core/conflict_detector.object_server_table`` returns a copy of the table, or
``None`` for a non-object table: a list such as ``[[name, entry]]`` must never
be coerced into entries, because the cleanup and profile proofs would then
"prove" and remove an entry APM never wrote. Closed world over the MCP
adapters and the MCP install code: no ``dict(<config>.get(<servers key>))``
and no ``<config>.get(<servers key>) or {}`` outside the owner.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "mutation_writes.mcp_server_table_shape"
GUARD_ID = "hooks-integrations-mcp-server-table-shape"
GROUP = "mutation_writes"

_OWNER = "src/apm_cli/core/conflict_detector.py"
_SCANNED_TREES = ("src/apm_cli/adapters/client/", "src/apm_cli/install/mcp/")
_SCANNED_FILES = ("src/apm_cli/core/receipt_root.py",)
_SERVERS_KEYS = frozenset({"mcp_servers_key"})


def _reads_server_table(node: ast.AST) -> bool:
    """``<config>.get(<...>.mcp_servers_key, ...)``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and bool(node.args)
        and isinstance(node.args[0], ast.Attribute)
        and node.args[0].attr in _SERVERS_KEYS
    )


def _coercions(tree: ast.AST) -> list[ast.AST]:
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "dict"
            and any(_reads_server_table(inner) for arg in node.args for inner in ast.walk(arg))
        ) or (
            isinstance(node, ast.BoolOp)
            and isinstance(node.op, ast.Or)
            and _reads_server_table(node.values[0])
        ):
            found.append(node)
    return found


def _check_mcp_server_table_shape(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    owner, failures = checked_facts(provider, _OWNER, RULE_ID, require_python=True)
    findings.extend(failures)
    if not failures:
        text = source_text(owner)
        if "def object_server_table(" not in text or (
            "servers = object_server_table(existing_config, key)" not in text
        ):
            findings.append(
                violation(
                    RULE_ID,
                    _OWNER,
                    "object_server_table must exist and MCPConflictDetector.server_table "
                    "must read the table through it",
                )
            )
    scanned = sorted(
        {*(p for tree in _SCANNED_TREES for p in python_paths(provider, under=tree))}
        | set(_SCANNED_FILES)
    )
    for path in scanned:
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if "mcp_servers_key" not in text:
            continue
        for node in _coercions(ast.parse(text, filename=path)):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"line {node.lineno}: an MCP server table is coerced; read it through "
                    "core/conflict_detector.object_server_table, which never turns a "
                    "non-object table into entries (#5653)",
                )
            )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="Only core/conflict_detector.object_server_table decides an MCP server table's shape.",
        check=_check_mcp_server_table_shape,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
