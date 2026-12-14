"""THROWAWAY mutant cells for #6166; never merged.

Each case runs a real #6166 cell with APM_MUTANT_6166 selecting one mutant in
src, so each case is expected to FAIL (RED). The real cells stay green.
"""

from __future__ import annotations

import pytest

from tests.lifecycle.scenarios import test_user_skill_folders as cells

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I5"),
]

_CASES = {
    "OVERRIDE": "test_a_user_install_writes_skills_once_to_folders_each_harness_reads",
    "OVERLAP": "test_a_user_install_writes_skills_once_to_folders_each_harness_reads",
    "MIGRATION": "test_a_reinstall_keeps_and_names_an_edited_earlier_opencode_copy",
}


@pytest.mark.parametrize("mutant", sorted(_CASES))
def test_mutant_6166(lifecycle_world, mutant: str) -> None:
    lifecycle_world.env["APM_MUTANT_6166"] = mutant
    getattr(cells, _CASES[mutant])(lifecycle_world)
