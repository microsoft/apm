"""Guard the recreated-root proof: it runs on every OS (#6332).

A recreated root (same path, scope and installation, another inode) rebinds a
receipt only when every recorded file or entry proves it, through
``core/receipt_root.memoized_proof``. ``deployment_ledger._ROOT_DEVICE_REBIND_SUPPORTED``
gates only the st_dev-only rebind and the birth time; read anywhere in
``install/mcp/write_receipts.py`` or in ``receipt_root.rebinds`` it would switch
the proof off on Windows again. The check reads the AST: a comment or docstring
naming the flag neither trips nor satisfies it.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts
from scripts.architecture_linter.models import Rule, Violation

RULE = "contracts-tooling-recreated-root-proof-every-os"
RECEIPT_ROOT = "src/apm_cli/core/receipt_root.py"
MCP_RECEIPTS = "src/apm_cli/install/mcp/write_receipts.py"
FLAG = "_ROOT_DEVICE_REBIND_SUPPORTED"


def _reads_flag(node: ast.AST) -> bool:
    return any(
        (isinstance(child, ast.Name) and child.id == FLAG)
        or (isinstance(child, ast.Attribute) and child.attr == FLAG)
        for child in ast.walk(node)
    )


def _calls(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == name
        for child in ast.walk(node)
    )


def check_recreated_root_gate(provider: FactsProvider) -> tuple[Violation, ...]:
    """The recreated-root proof never reads the device-rebind platform flag."""
    findings: list[Violation] = []
    facts, failures = checked_facts(provider, RECEIPT_ROOT, RULE, require_python=True)
    findings.extend(failures)
    if facts is not None and facts.tree_index is not None:
        rebinds = facts.tree_index.function("rebinds")
        if rebinds is None or not _calls(rebinds, "memoized_proof"):
            findings.append(
                _summary(RULE, RECEIPT_ROOT, "rebinds must prove through memoized_proof")
            )
        elif _reads_flag(rebinds):
            findings.append(_summary(RULE, RECEIPT_ROOT, f"rebinds must not read {FLAG} (#6332)"))
    facts, failures = checked_facts(provider, MCP_RECEIPTS, RULE, require_python=True)
    findings.extend(failures)
    root = None if facts is None or facts.tree_index is None else facts.tree_index.root
    if root is not None and _reads_flag(root):
        findings.append(_summary(RULE, MCP_RECEIPTS, f"the MCP receipt proof must not read {FLAG}"))
    return tuple(findings)


RULES = (
    Rule(
        id=RULE,
        group="contracts_tests",
        guard_ids=(RULE,),
        description="The recreated-root proof runs on every OS, Windows included.",
        check=check_recreated_root_gate,
    ),
)
