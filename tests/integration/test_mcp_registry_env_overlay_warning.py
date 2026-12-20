"""An apm.yml ``env:`` value a target does not write is named in the runtime warning (#7203).

PROMISE: P-LAW-outcome.status_matches_state -- the install output says what was
written: for a registry MCP server, a static ``env:`` value set in apm.yml is
written by OpenCode (as authored) and the targets that write literal values (as
the collected value); Claude Code and Copilot keep references and write
``${VAR}``, in ``env`` or a Docker ``-e`` argument, so their warning about a
variable resolved at runtime also says the apm.yml value was not written.
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project DEPTH=0 GATE=none
NET=loopback-registry; TGT=claude and copilot (reference), codex (literal control),
and every project-scope target for the bytes cell; PKG=npm and oci (Docker ``-e``).

No MCP config byte changes: the bytes cell compares every target's config with
main 970ee2ed. Writing the authored value for every target is #7206.
"""

from __future__ import annotations

import json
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
_MAIN = json.loads(
    (
        Path(__file__).parents[1]
        / "fixtures"
        / "mcp_registry_env_overlay_7203"
        / "main_970ee2ed.json"
    ).read_text(encoding="utf-8")
)["configs"]
_LABELS = {"claude": "Claude Code", "copilot": "Copilot (.mcp.json)"}


def _package(kind: str) -> dict:
    return {
        "registryType": kind,
        "identifier": "@acme/log-server" if kind == "npm" else "acme/log-server",
        "version": "1.0.0",
        "transport": {"type": "stdio"},
        "environmentVariables": [{"name": "LOG_LEVEL", "isRequired": True}],
    }


@pytest.fixture
def scenes() -> Iterator[list[HarnessScene]]:
    opened: list[HarnessScene] = []
    try:
        yield opened
    finally:
        for scene in opened:
            scene.close()


def _scene(opened: list[HarnessScene], root: Path, binary: Path, kind: str = "npm") -> HarnessScene:
    """A project whose apm.yml sets ``LOG_LEVEL: debug`` on a registry *kind* package."""
    result = HarnessScene.create(root / f"scene-{len(opened)}", binary)
    opened.append(result)
    for name in ("LOG_LEVEL", "GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_E2E_TESTS"):
        result.env.pop(name, None)
    result.env["APM_NO_CACHE"] = "1"
    result.env["MCP_REGISTRY_URL"] = result.start_registry(
        {
            "name": _SERVER,
            "description": "env overlay fixture",
            "version": "1.0.0",
            "packages": [_package(kind)],
        }
    )
    result.write_manifest([{"name": _SERVER, "env": {"LOG_LEVEL": "debug"}}], user=False)
    return result


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_a_reference_target_names_the_apm_yml_value_it_did_not_write(
    tmp_path: Path, apm_binary_path: Path, scenes: list[HarnessScene], target: str
) -> None:
    scene = _scene(scenes, tmp_path, apm_binary_path)
    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    (entry,) = scene.servers(target, user=False).values()
    assert entry["env"] == {"LOG_LEVEL": "${LOG_LEVEL}"}
    label = _LABELS[target]
    assert f"{_NOT_WRITTEN} {label}; export it before starting {label}." in flat(
        result.stdout + result.stderr
    ), describe(result)


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_a_docker_package_names_the_apm_yml_value_its_e_argument_did_not_write(
    tmp_path: Path, apm_binary_path: Path, scenes: list[HarnessScene], target: str
) -> None:
    """A registry Docker package carries the variable as ``-e LOG_LEVEL=${LOG_LEVEL}``."""
    scene = _scene(scenes, tmp_path, apm_binary_path, "oci")
    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    (entry,) = scene.servers(target, user=False).values()
    assert "LOG_LEVEL=${LOG_LEVEL}" in entry["args"], entry
    assert "env" not in entry, entry
    label = _LABELS[target]
    assert f"{_NOT_WRITTEN} {label}; export it before starting {label}." in flat(
        result.stdout + result.stderr
    ), describe(result)


def test_a_literal_target_writes_the_apm_yml_value_and_adds_no_warning(
    tmp_path: Path, apm_binary_path: Path, scenes: list[HarnessScene]
) -> None:
    scene = _scene(scenes, tmp_path, apm_binary_path)
    result = scene.install("codex", user=False)

    assert result.returncode == 0, describe(result)
    (entry,) = scene.servers("codex", user=False).values()
    assert entry["env"] == {"LOG_LEVEL": "debug"}
    assert _NOT_WRITTEN not in flat(result.stdout + result.stderr), describe(result)


@pytest.mark.parametrize("case", sorted(_MAIN))
def test_every_target_writes_the_same_mcp_config_bytes_as_main(
    tmp_path: Path, apm_binary_path: Path, scenes: list[HarnessScene], case: str
) -> None:
    """Only the warning changes: each target's MCP config is byte for byte main's."""
    kind, target = case.split("-", 1)
    scene = _scene(scenes, tmp_path, apm_binary_path, kind)
    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    path = scene.config_path(target, user=False)
    written = path.read_bytes().decode("utf-8") if path.exists() else None
    assert written == _MAIN[case], describe(result)
