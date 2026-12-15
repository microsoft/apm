"""A reinstall renders an APM-written MCP entry only from declared values.

PROMISE: P-INV-I7 -- nothing is kept silently: a value the declaration does not
supply leaves the entry APM wrote (source: .agents/skills/apm-lifecycle-tests, I7).
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project|user DEPTH=0
NET=loopback-registry; TGT over the five harness files that keep an entry.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.integration._harness_output_kit import HarnessScene, describe

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_VALUE = "shared-env-value-41"
_SERVER = "io.github.apm-fixture/acme"
_ENTRY = "acme"
_VARIABLE = "ACME_API_KEY"
# APM's own environment, in the order it reads it.
_APM_ENVIRONMENT = ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "GITHUB_COPILOT_PAT")
_HAND = {"command": "node", "args": ["hand.js"], "env": {_VARIABLE: _VALUE}}
# These render a reference or skip the server, so no literal is ever written: guards.
_REFERENCE_ONLY = {("claude", True), ("antigravity", False)}
_CELLS = [
    pytest.param("windsurf", True, id="windsurf-user"),
    pytest.param("hermes", True, id="hermes-user"),
    pytest.param("claude", True, id="claude-user"),
    pytest.param("antigravity", False, id="antigravity-project"),
    pytest.param("codex", False, id="codex-project"),
]


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(variable: dict[str, Any]) -> dict:
    return {
        "name": _SERVER,
        "description": "acme fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@acme/mcp",
                "transport": {"type": "stdio"},
                "environmentVariables": [variable],
            }
        ],
    }


def _seed_hand_written(path: Path) -> None:
    """A user-written entry and setting beside APM's, in the file's own format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".toml":
        path.write_text(
            'model = "local"\n\n[mcp_servers.hand]\ncommand = "node"\nargs = ["hand.js"]\n\n'
            f'[mcp_servers.hand.env]\n{_VARIABLE} = "{_VALUE}"\n',
            encoding="utf-8",
        )
    elif path.suffix == ".yaml":
        document = {"model": {"provider": "local"}, "mcp_servers": {"hand": _HAND}}
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    else:
        key = "mcpServers"
        path.write_text(json.dumps({"theme": "dark", key: {"hand": _HAND}}), encoding="utf-8")


def _load(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        return tomllib.loads(text)
    if path.suffix == ".yaml":
        return yaml.safe_load(text) or {}
    return json.loads(text)


def _servers_of(document: dict[str, Any]) -> dict[str, Any]:
    return dict(document.get("mcpServers") or document.get("mcp_servers") or {})


def _env(entry: dict[str, Any]) -> dict[str, Any]:
    return dict(entry.get("env") or {})


@pytest.mark.parametrize(("target", "user"), _CELLS)
def test_reinstall_renders_only_declared_server_values(
    scene: HarnessScene, target: str, user: bool
) -> None:
    # The registry serves this dict by reference, so the test can change it between runs.
    variable = {"name": _VARIABLE, "required": True, "description": "acme", "value": _VALUE}
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(variable))
    for marker in (*_APM_ENVIRONMENT, "APM_E2E_TESTS"):
        scene.env.pop(marker, None)
    scene.env.update({_APM_ENVIRONMENT[0]: _VALUE, "APM_NO_CACHE": "1"})
    scene.write_manifest([_SERVER], user=user)
    path = scene.config_path(target, user=user)
    _seed_hand_written(path)

    first = scene.install(target, user=user)
    assert first.returncode == 0, describe(first)
    seeded = scene.servers(target, user=user)
    if (target, user) not in _REFERENCE_ONLY:
        assert _env(seeded[_ENTRY]).get(_VARIABLE) == _VALUE, (seeded, describe(first))
    before = _load(path)

    variable.pop("value")
    variable["required"] = False
    second = scene.install(target, user=user)

    assert second.returncode == 0, describe(second)
    after = _load(path)
    servers = scene.servers(target, user=user)
    if (target, user) not in _REFERENCE_ONLY:
        assert _ENTRY in servers, servers
    assert _env(servers.get(_ENTRY, {})).get(_VARIABLE) != _VALUE, servers
    assert servers["hand"] == _servers_of(before)["hand"], servers
    others = {
        key: value for key, value in after.items() if key not in {"mcpServers", "mcp_servers"}
    }
    assert others == {
        key: value for key, value in before.items() if key not in {"mcpServers", "mcp_servers"}
    }
    assert path.read_text(encoding="utf-8").count(_VALUE) == 1
    assert _VALUE not in second.stdout + second.stderr

    settled = path.read_bytes()
    third = scene.install(target, user=user)
    assert third.returncode == 0, describe(third)
    assert path.read_bytes() == settled
