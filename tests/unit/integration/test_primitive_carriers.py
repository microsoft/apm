"""Carry-equivalence has one owner: ``apm_cli.integration.primitive_carriers``.

The parity cell pins the refactor that moved the rule out of the install
warning: for every registry target and every set of shipped kinds, the owner
gives exactly what the removed inline expression gave. The guard cell keeps
the install warning and the harness contract on the owner.
"""

from __future__ import annotations

import ast
from itertools import combinations
from pathlib import Path

import pytest

from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives
from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    target_compile_family,
    target_supports_primitive,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

ROOT = Path(__file__).resolve().parents[3]
OWNER = "apm_cli.integration.primitive_carriers"
CONSUMERS = (
    "src/apm_cli/install/target_warnings.py",
    "tests/lifecycle/harness_contract.py",
)
# Modules that read carry-equivalence and must not re-declare it.
NO_REDERIVATION = (*CONSUMERS, "tests/lifecycle/obligations.py")

_KINDS = ("agents", "prompts", "instructions", "hooks")


def _removed_inline_rule(target, shipped):
    """The expression target_warnings.py held before the owner existed (verbatim)."""
    primitive_dirs = {
        "agents": ("agents",),
        "prompts": ("prompts", "commands"),
        "instructions": ("instructions",),
        "hooks": ("hooks",),
    }
    found = [
        subdir
        for subdir, carriers in primitive_dirs.items()
        if not any(target_supports_primitive(target, carrier) for carrier in carriers)
        and not (subdir == "instructions" and target_compile_family(target))
        and subdir in shipped
    ]
    return tuple(sorted(set(found)))


_SUBSETS = [set(combo) for size in range(len(_KINDS) + 1) for combo in combinations(_KINDS, size)]


@pytest.mark.parametrize("name", sorted(KNOWN_TARGETS))
def test_the_owner_matches_the_removed_inline_rule(name: str) -> None:
    target = KNOWN_TARGETS[name]
    for shipped in _SUBSETS:
        assert uncarried_primitives(target, shipped) == _removed_inline_rule(target, shipped), (
            name,
            sorted(shipped),
        )


def test_the_owner_covers_every_kind_the_warning_scans() -> None:
    assert tuple(PRIMITIVE_CARRIERS) == _KINDS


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
