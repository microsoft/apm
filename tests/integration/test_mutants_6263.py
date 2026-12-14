"""Throwaway mutant gate for #6263 (QL 21:33): each mutant turns its decisive cell RED.

Never merged. ``APM_MUTANT`` switches on exactly one mutant in src.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-INV-I4"),
]

_T = "tests/integration/test_install_package_drops_hooks_lifecycle.py"
_MUTANTS = {
    "skip-retirement": f"{_T}::test_a_pull_that_drops_a_hook_package_retires_its_entry",
    "no-work-gate-off": f"{_T}::test_a_pull_that_drops_the_last_hook_package_retires_its_entry",
    "manual-remedy-off": f"{_T}::test_a_pulled_drop_keeps_an_entry_the_user_edited_and_names_it",
}


def _run(node: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-p", "no:cacheprovider", "-p", "no:xdist"],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )


@pytest.mark.parametrize("mutant", sorted(_MUTANTS))
def test_mutant_turns_its_decisive_cell_red(mutant: str) -> None:
    node = _MUTANTS[mutant]
    result = _run(node, dict(os.environ, APM_MUTANT=mutant))
    print(f"MUTANT {mutant} -> {node} rc={result.returncode}")
    assert result.returncode == 1, result.stdout[-3000:] + result.stderr[-2000:]
    assert f"FAILED {node}" in result.stdout, result.stdout[-3000:]


def test_none_every_decisive_cell_passes_without_a_mutant() -> None:
    """R-MUTANT-ISOLATION (a): with APM_MUTANT unset, every decisive cell is green."""
    env = {key: value for key, value in os.environ.items() if key != "APM_MUTANT"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *sorted(_MUTANTS.values()),
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    print(f"MUTANT none rc={result.returncode}")
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
