"""THROWAWAY heal mutants for #6065 on the linear matcher (draft PR only, never merged).

Each case sets APM_6065_MUTANT=<id>, which disables one check in
mcp_env_reference.retired_placeholders, and runs one decisive cell.
Every case is EXPECTED TO FAIL.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration import test_mcp_heal_check_bound as bound
from tests.integration import test_mcp_unresolved_placeholder_lifecycle as cells
from tests.integration._harness_output_kit import HarnessScene
from tests.unit import test_mcp_env_reference as units

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

_SCENE_CASES = {
    "M-a-every-placeholder": (
        "M-a",
        cells.test_braces_inside_a_resolved_value_are_not_a_retired_placeholder,
    ),
    "M-b-no-literal-match": (
        "M-b",
        lambda scene: cells.test_an_edit_beside_an_old_placeholder_is_kept(
            scene, "same-arg-append"
        ),
    ),
    "M-c-no-field-equality": (
        "M-c",
        lambda scene: cells.test_an_edit_beside_an_old_placeholder_is_kept(scene, "other-field"),
    ),
}


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


@pytest.mark.parametrize("case", list(_SCENE_CASES))
def test_heal_mutant_turns_its_cli_cell_red(scene: HarnessScene, case: str) -> None:
    mutant, cell = _SCENE_CASES[case]
    scene.env["APM_6065_MUTANT"] = mutant
    cell(scene)
    assert scene.project.exists()


def test_m_e_regex_restored_turns_the_bound_cell_red(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_6065_MUTANT", "M-e")
    bound.test_the_heal_check_is_linear_in_the_value("{P0}{P1}{P2}x", "y" * 50_000 + "z", False)
    assert True


def test_m_f_rfind_middles_turns_the_order_cell_red(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_6065_MUTANT", "M-f")
    units.test_a_retired_placeholder_heals_only_its_exact_render(
        "${A}-${B}-${C}", "${A}-${B}-${C}", "x-y-z", True
    )
    assert True
