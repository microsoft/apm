"""Throwaway mutant gate for #6198 (QL 21:33): each mutant turns its decisive cell RED.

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
    pytest.mark.promise("P-INV-I6"),
]

_T = "tests/unit/test_diagnostics.py"
_MUTANTS = {
    "no-sanitize": f"{_T}::test_every_rendered_field_shows_a_control_byte_as_an_escape[esc]",
    "question-mark": f"{_T}::test_distinct_non_ascii_packages_stay_distinct_and_are_counted_apart",
    "flatten-lines": f"{_T}::test_a_verbose_multi_line_detail_keeps_its_line_breaks_and_indent",
    "names-keep-newline": f"{_T}::test_a_package_name_with_a_line_break_renders_on_one_line",
    "split-before-escape": f"{_T}::test_a_drift_detail_shows_a_line_splitting_control_as_an_escape",
}


@pytest.mark.parametrize("mutant", sorted(_MUTANTS))
def test_mutant_turns_its_decisive_cell_red(mutant: str) -> None:
    node = _MUTANTS[mutant]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-p", "no:cacheprovider", "-p", "no:xdist"],
        env=dict(os.environ, APM_MUTANT=mutant),
        capture_output=True,
        text=True,
        timeout=600,
    )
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
            *sorted(set(_MUTANTS.values())),
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    print(f"MUTANT none rc={result.returncode}")
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
