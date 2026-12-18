"""O11 on a manual harness-check step validates every vendor file (#6513).

J05 step 4 runs no command: O11 checks every vendor file the project holds (the
plugin tree and catalog step 3 deployed under .agents/plugins/) against the
recorded Claude Code shapes. No apm command names those files yet, so the step
stays uncredited (J|J05|4|O11, known failing on #6513); these cells pin the check
it runs and its negative controls.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.journeys.test_journeys import JourneyRun, _credited, _StepFacts

pytestmark = [pytest.mark.component, pytest.mark.promise("P-DOC-journey-index")]

_MANUAL = {"n": 4, "run": [], "exit": 0}
_MARKETPLACE = ".agents/plugins/.claude-plugin/marketplace.json"
_PLUGIN = ".agents/plugins/commit-commands/.claude-plugin/plugin.json"
_CATALOG = {
    "name": "apm-p-2f4bb778",
    "owner": {"name": "APM"},
    "plugins": [{"name": "commit-commands", "source": "./commit-commands"}],
}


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
    deployed = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.json"))

    problems = _o11(tmp_path)

    assert deployed == sorted(r for r, d in ((_PLUGIN, plugin), (_MARKETPLACE, catalog)) if d)
    assert problems == expected
    # A step with no command has no CLI result to anchor a receipt: never credited.
    assert not _credited(_MANUAL, "O11")


_DECLARED = {"n": 4, "run": [], "exit": 0, "vendor_files": [_MARKETPLACE, _PLUGIN]}


@pytest.mark.parametrize(
    ("present", "missing"),
    [
        ((_MARKETPLACE, _PLUGIN), []),
        ((_PLUGIN,), [_MARKETPLACE]),
        ((_MARKETPLACE,), [_PLUGIN]),
    ],
    ids=["catalog-and-plugin-tree", "catalog-missing", "plugin-tree-missing"],
)
def test_o11_requires_every_vendor_file_the_step_declares(
    tmp_path: Path, present: tuple[str, ...], missing: list[str]
) -> None:
    """#6839 review: a valid plugin.json without the catalog, or the catalog without the
    plugin tree, never credits O11; each declared vendor file must exist (J05:4)."""
    payload = {_PLUGIN: {"name": "commit-commands"}, _MARKETPLACE: _CATALOG}
    for relative in present:
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(json.dumps(payload[relative]), encoding="utf-8")
    stub = SimpleNamespace(world=SimpleNamespace(project=tmp_path))

    problems = JourneyRun._o11(stub, _StepFacts(_DECLARED, [], [], None, None))

    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.json")) == sorted(
        present
    )
    assert problems == [
        f"{r}: the step declares this vendor file, but it is missing" for r in missing
    ]
