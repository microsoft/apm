"""THROWAWAY mutant cells for #6115 (draft PR only, never merged).

Each case runs one decisive v4 cell with APM_V4_MUTANT=<id> set in the scene's
environment, which disables exactly one owner decision in mcp_env_reference.
Every case is EXPECTED TO FAIL: a green case means the cell does not guard it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration import test_mcp_unexpanded_argument_lifecycle as cells
from tests.integration._harness_output_kit import HarnessScene

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

_CASES = {
    "M_INPUT": lambda scene: cells.test_an_input_reference_is_skipped_with_one_warning(
        scene, "cursor", "args"
    ),
    "M_CODEX_PROJECT": cells.test_codex_project_scope_skips_and_writes_no_value,
    "M_CODEX_USER": lambda scene: cells.test_codex_user_scope_resolves_an_argument_reference(
        scene, "dollar"
    ),
    "M_WARN": lambda scene: cells.test_an_unexpanded_argument_reference_warns_once(
        scene, "windsurf", "dollar"
    ),
    "M_REPORT": cells.test_codex_user_scope_refuses_an_unset_argument_reference,
}


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


@pytest.mark.parametrize("mutant", list(_CASES))
def test_mutant_turns_its_cell_red(scene: HarnessScene, mutant: str) -> None:
    scene.env["APM_V4_MUTANT"] = mutant
    _CASES[mutant](scene)
    assert scene.project.exists()
