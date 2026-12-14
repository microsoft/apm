"""A reinstall names an unfilled required MCP variable once per install.

The first install writes the server with the variable set; the variable is
then unset, so each later install re-renders the existing entry and names the
variable. Each install prints that warning once (the runner also refuses any
repeated stdout line).

PROMISE: P-INV-I7 -- a required variable APM does not fill is named once per
install (source: .agents/skills/apm-lifecycle-tests, I7).
CELL: OP=install then reinstall SRC=registry PRIM=mcp SCOPE=project GATE=non-interactive
NET=loopback-registry; TGT parametrized over every MCP-capable shipped target.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import (
    _PROJECT_CONFIGS,
    HarnessScene,
    describe,
    warning_segments,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_SERVER = "io.github.apm-fixture/once"
_VARIABLE = "ONCE_FIXTURE_KEY"
_WARNING = "Required environment variables have no default value"
# ``vscode`` is an alias of ``copilot`` and writes the same file.
_TARGETS = sorted(name for name in _PROJECT_CONFIGS if name != "vscode")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _registry_document() -> dict:
    return {
        "name": _SERVER,
        "description": "once fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@fixture/once-mcp",
                "transport": {"type": "stdio"},
                "environmentVariables": [
                    {"name": _VARIABLE, "required": True, "description": "fixture key"}
                ],
            }
        ],
    }


@pytest.mark.parametrize("target", _TARGETS)
def test_reinstall_names_an_unfilled_required_variable_once(
    scene: HarnessScene, target: str
) -> None:
    registry = scene.start_registry(_registry_document())
    scene.write_manifest([{"name": _SERVER, "registry": registry}], user=False)
    scene.env[_VARIABLE] = "fixture-value"
    first = scene.install(target, user=False)
    assert first.returncode == 0, describe(first)
    scene.env.pop(_VARIABLE)

    counts = []
    for _attempt in ("reinstall", "later"):
        result = scene.install(target, user=False)
        assert result.returncode == 0, describe(result)
        counts.append(sum(_WARNING in segment for segment in warning_segments(result)))

    assert max(counts) <= 1, (target, counts)
    assert len(set(counts)) == 1, (target, counts)
