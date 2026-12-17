"""One owner computes the MCP runtime set install and audit judge held entries by (#6655).

Install and audit each derived that set once, and their verdicts drifted apart three
times (profile names, the ledger, the user-scope default). Every value that flows
into a ``selected_runtimes`` argument or variable must come from
``mcp_destinations.mcp_runtime_selection`` (or pass a ``selected_runtimes``
parameter through unchanged, or name the no-decision sentinel).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apm_cli.utils.paths import portable_relpath

pytestmark = [pytest.mark.unit]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
_OWNER = "mcp_runtime_selection"
_PASSTHROUGH = {"selected_runtimes", "UNKNOWN_RUNTIMES"}


def _sourced(node: ast.AST | None) -> bool:
    """Whether *node* is the owner's call, a pass-through, or a choice between those."""
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in _PASSTHROUGH
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name == _OWNER
    if isinstance(node, ast.IfExp):
        return _sourced(node.body) and _sourced(node.orelse)
    return False


def _offenders(text: str, label: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "selected_runtimes" and not _sourced(keyword.value):
                    found.append(f"{label}:{keyword.value.lineno}")
        elif isinstance(node, ast.Assign):
            names = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if "selected_runtimes" in names and not _sourced(node.value):
                found.append(f"{label}:{node.lineno}")
    return found


def test_only_the_owner_computes_the_runtime_set_install_and_audit_judge_by() -> None:
    texts = {
        portable_relpath(path, _SRC): path.read_text(encoding="utf-8")
        for path in sorted(_SRC.rglob("*.py"))
    }
    offenders = [hit for label, text in texts.items() for hit in _offenders(text, label)]
    sites = sum(text.count("selected_runtimes=") for text in texts.values())

    assert offenders == [], offenders
    assert sites >= 6, sites  # install's and audit's call chains are really inspected
    assert _OWNER in (_SRC / "install" / "mcp" / "mcp_destinations.py").read_text(encoding="utf-8")


def test_a_runtime_set_derived_outside_the_owner_is_caught() -> None:
    """The r4 drift: audit passing its target profile names instead of the owner's set."""
    mutant = "audit_claims(m, lock, root, selected_runtimes=[t.name for t in resolved_targets])\n"

    assert _offenders(mutant, "ci_checks.py") == ["ci_checks.py:1"]
    assert _offenders("selected_runtimes = decision.runtime_targets_for_scope()\n", "x") == ["x:1"]
