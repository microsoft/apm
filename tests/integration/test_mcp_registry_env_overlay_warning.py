"""An apm.yml ``env:`` value a target does not write is named in the runtime warning (#7203).

PROMISE: P-LAW-outcome.status_matches_state -- the install output says what was
written: for a registry MCP server, a static ``env:`` value set in apm.yml is
written as authored only by OpenCode and the targets that write literal values;
a target that keeps references writes ``${VAR}``, so the warning about a variable
resolved at runtime also says the apm.yml value was not written and must be exported.
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project DEPTH=0 GATE=none
NET=loopback-registry; TGT=claude (reference) and codex (literal control).

No MCP config byte changes: the cells pin what each target writes today. Writing
the authored value for every target is #7206.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import HarnessScene, describe, flat

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_SERVER = "io.github.apm-fixture/log-server"
_NOT_WRITTEN = "The value set in apm.yml for LOG_LEVEL is not written for"


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    for name in ("LOG_LEVEL", "GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_E2E_TESTS"):
        result.env.pop(name, None)
    result.env["APM_NO_CACHE"] = "1"
    result.env["MCP_REGISTRY_URL"] = result.start_registry(
        {
            "name": _SERVER,
            "description": "env overlay fixture",
            "version": "1.0.0",
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "@acme/log-server",
                    "version": "1.0.0",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [{"name": "LOG_LEVEL", "isRequired": True}],
                }
            ],
        }
    )
    result.write_manifest([{"name": _SERVER, "env": {"LOG_LEVEL": "debug"}}], user=False)
    try:
        yield result
    finally:
        result.close()


def test_a_reference_target_names_the_apm_yml_value_it_did_not_write(scene: HarnessScene) -> None:
    result = scene.install("claude", user=False)

    assert result.returncode == 0, describe(result)
    (entry,) = scene.servers("claude", user=False).values()
    assert entry["env"] == {"LOG_LEVEL": "${LOG_LEVEL}"}
    assert (
        f"{_NOT_WRITTEN} Claude Code; export it before starting Claude Code."
        in flat(result.stdout + result.stderr)
    ), describe(result)


def test_a_literal_target_writes_the_apm_yml_value_and_adds_no_warning(
    scene: HarnessScene,
) -> None:
    result = scene.install("codex", user=False)

    assert result.returncode == 0, describe(result)
    (entry,) = scene.servers("codex", user=False).values()
    assert entry["env"] == {"LOG_LEVEL": "debug"}
    assert _NOT_WRITTEN not in flat(result.stdout + result.stderr), describe(result)
