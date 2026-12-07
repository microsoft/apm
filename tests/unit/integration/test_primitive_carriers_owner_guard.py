"""The install warning and the harness contract read carry-equivalence from its owner.

Reads repository sources: each consumer imports
``apm_cli.integration.primitive_carriers``, and no consumer re-declares a
prompts/commands carrier.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-COMPAT-harness-conformance")]

ROOT = Path(__file__).resolve().parents[3]
OWNER = "apm_cli.integration.primitive_carriers"
CONSUMERS = (
    "src/apm_cli/install/target_warnings.py",
    "tests/lifecycle/harness_contract.py",
)
# Modules that read carry-equivalence and must not re-declare it.
NO_REDERIVATION = (*CONSUMERS, "tests/lifecycle/obligations.py")


def _imports(tree: ast.Module) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def _carrier_literals(tree: ast.Module) -> list[int]:
    """Lines of a str collection naming both prompts and commands (a carry re-derivation)."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            values = {e.value for e in node.elts if isinstance(e, ast.Constant)}
            if {"prompts", "commands"} <= values:
                lines.append(node.lineno)
    return lines


@pytest.mark.parametrize("path", CONSUMERS)
def test_consumers_import_the_owner(path: str) -> None:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    assert OWNER in _imports(tree), f"{path} does not import {OWNER}"


@pytest.mark.parametrize("path", NO_REDERIVATION)
def test_no_consumer_re_derives_carry_equivalence(path: str) -> None:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    assert _carrier_literals(tree) == [], f"{path} re-declares a prompts/commands carrier"
