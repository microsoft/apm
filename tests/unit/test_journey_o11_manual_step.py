"""A manual harness-check step credits O11, the vendor-shape check it runs (#6513).

A step with no commands (J05 step 4) checks every vendor file the project holds
against the recorded vendor shapes. That is the one law such a step can credit:
nothing else is observed there.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.journeys.test_journeys import JourneyRun, _credited, _StepFacts

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-runtime.deployed_plugin_matches_vendor_shape"),
]

_MANUAL = {"n": 4, "run": [], "exit": 0}
_MARKETPLACE = ".agents/plugins/.claude-plugin/marketplace.json"
_PLUGIN = ".agents/plugins/commit-commands/.claude-plugin/plugin.json"
_CATALOG = {
    "name": "apm-p-2f4bb778",
    "owner": {"name": "APM"},
    "plugins": [{"name": "commit-commands", "source": "./commit-commands"}],
}


def test_o11_is_the_only_law_a_command_less_step_credits() -> None:
    """O11 is credited on a manual step; a law that needs a command result stays uncredited."""
    assert _credited(_MANUAL, "O11")
    assert not any(_credited(_MANUAL, law) for law in ("O3", "O4", "O6", "O9", "KEY", "FORBID"))
    assert _credited({**_MANUAL, "run": ["apm install"]}, "O9")


def _o11(project: Path) -> list[str]:
    stub = SimpleNamespace(world=SimpleNamespace(project=project))
    return JourneyRun._o11(stub, _StepFacts(_MANUAL, [], [], None, None))


@pytest.mark.parametrize(
    ("plugin", "catalog", "expected"),
    [
        ({"name": "commit-commands"}, _CATALOG, []),
        ({"description": "x"}, _CATALOG, [f"{_PLUGIN}: name must be a string"]),
        (
            {"name": "commit-commands"},
            {**_CATALOG, "owner": {}},
            [f"{_MARKETPLACE}: owner.name is required"],
        ),
        (None, None, ["the step leaves no vendor file to validate"]),
    ],
    ids=["deployed-tree", "plugin-without-name", "catalog-without-owner", "no-vendor-file"],
)
def test_o11_on_a_manual_step_checks_the_deployed_plugin_tree(
    tmp_path: Path, plugin: dict | None, catalog: dict | None, expected: list[str]
) -> None:
    """The deployed plugin.json and marketplace.json must match the Claude Code shapes; a
    malformed one, or none at all, fails O11 (negative controls)."""
    for relative, data in ((_PLUGIN, plugin), (_MARKETPLACE, catalog)):
        if data is not None:
            (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / relative).write_text(json.dumps(data), encoding="utf-8")

    assert _o11(tmp_path) == expected
