"""Throwaway mutant gate for #4701 (QL 21:33): each mutant turns its decisive cell RED.

Never merged. Each case runs one decisive lifecycle cell with ``APM_MUTANT``
set, which switches on exactly one mutant in src; the cell must fail.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-deployment-provenance-state"),
]

_L = "tests/integration/test_receipt_orphan_cleanup_lifecycle.py"
_MUTANTS = {
    "frozen-leftover": f"{_L}::test_frozen_and_audit_agree_on_a_receipted_leftover",
    "frozen-own-predicate": (
        "tests/integration/test_lock_derived_expected_state_lifecycle.py"
        "::test_stale_module_copy_keeps_locked_skill_subset_on_first_frozen_install"
    ),
    "frozen-unheld": f"{_L}::test_edited_unclaimed_file_is_kept_and_named_once",
    "leftover-before-preflight": (
        "tests/integration/test_unmanaged_skill_preflight_matrix.py"
        "::test_refusal_preserves_plan_then_narrowing_and_correction_converge"
        "[native-True-False-project]"
    ),
    "self-key": f"{_L}::test_an_unlisted_local_skill_of_the_project_is_never_a_leftover",
    "target-override": f"{_L}::test_a_target_flag_cleans_that_harness_after_the_last_dependency",
    "pending-missing": f"{_L}::test_a_file_moved_aside_then_restored_by_the_user_is_kept[last-dependency]",
    "stale-receipt": f"{_L}::test_a_file_moved_aside_then_restored_by_the_user_is_kept[survivor]",
    "audit-ci": f"{_L}::test_audit_ci_reports_the_unclaimed_receipted_file_read_only",
}


@pytest.mark.parametrize("mutant", sorted(_MUTANTS))
def test_mutant_turns_its_decisive_cell_red(mutant: str) -> None:
    node = _MUTANTS[mutant]
    env = dict(os.environ, APM_MUTANT=mutant)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-p", "no:cacheprovider", "-p", "no:xdist"],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    print(f"MUTANT {mutant} -> {node} rc={result.returncode}")
    print(result.stdout[-3000:])
    assert result.returncode == 1, result.stdout[-3000:] + result.stderr[-2000:]
    assert f"FAILED {node}" in result.stdout, result.stdout[-3000:]
