"""The crash grid's known-red ceiling only shrinks (#5515 O18, QL ruling R-O18-4)."""

from __future__ import annotations

import ast

import pytest

from tests.lifecycle import harness_ratchet
from tests.lifecycle.crash import kill_points

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_REGISTRY = "tests/lifecycle/crash/kill_points.py"


def ceiling_in(source: str) -> int | None:
    """``KNOWN_RED_CEILING`` assigned at module level in *source*, or ``None``."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "KNOWN_RED_CEILING" for t in node.targets)
            and isinstance(node.value, ast.Constant)
        ):
            return int(node.value.value)
    return None


def test_the_ceiling_is_read_from_the_registry_source() -> None:
    assert ceiling_in("KNOWN_RED_CEILING = 3\n") == 3
    assert ceiling_in("OTHER = 3\n") is None


def test_the_known_red_ceiling_never_grows_against_the_base() -> None:
    commit = harness_ratchet.resolve_base_commit()
    if commit is None:
        pytest.skip("outside CI and origin/main is not available")
    shown = harness_ratchet._git(harness_ratchet.ROOT, "show", f"{commit}:{_REGISTRY}")
    if shown.returncode != 0:
        pytest.skip(f"the base {commit[:12]} has no kill-point registry yet")
    base = ceiling_in(shown.stdout)
    assert base is not None, "the base registry has no KNOWN_RED_CEILING"
    assert base >= kill_points.KNOWN_RED_CEILING, (
        f"KNOWN_RED_CEILING grew from {base} to {kill_points.KNOWN_RED_CEILING}: "
        "a new known-red cell needs QL's ruling and its own review"
    )
