"""An npm MCP package named in its runtime arguments is launched once (#5881).

PROMISE: P-OWN-mcp-package-launcher -- one owner decides the MCP package
launcher argv; every harness writes the package operand once (source:
.apm/architecture/owners/hooks-integrations.json).
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project NET=loopback-registry
REGISTRY=npm RUNTIME_ARGS={bare, pinned}; TGT in {gemini, antigravity}, copilot
as the control.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import HarnessScene, describe

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-package-launcher"),
]

_SERVER = "io.github.apm-fixture/npm-srv"
_PACKAGE = "@scope/srv"
_RUNTIME = {
    "bare": ([_PACKAGE], ["-y", _PACKAGE]),
    "pinned": (["-y", f"{_PACKAGE}@1.2.3"], ["-y", f"{_PACKAGE}@1.2.3"]),
}


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(runtime: list[str]) -> dict:
    return {
        "name": _SERVER,
        "description": "npm launcher fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": _PACKAGE,
                "runtimeHint": "npx",
                "transport": {"type": "stdio"},
                "runtimeArguments": [{"type": "positional", "value": v} for v in runtime],
            }
        ],
    }


@pytest.mark.parametrize("shape", list(_RUNTIME))
@pytest.mark.parametrize("target", ["gemini", "antigravity", "copilot"])
def test_a_package_named_in_its_runtime_arguments_is_launched_once(
    scene: HarnessScene, target: str, shape: str
) -> None:
    runtime, expected = _RUNTIME[shape]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(runtime))
    scene.write_manifest([_SERVER], user=False)

    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    servers = scene.servers(target, user=False)
    assert len(servers) == 1, servers
    entry = next(iter(servers.values()))
    assert entry["command"] == "npx", entry
    assert entry["args"] == expected, entry
    # I2: a converged repeat rewrites nothing.
    before = scene.config_path(target, user=False).read_bytes()
    assert scene.install(target, user=False).returncode == 0
    assert scene.config_path(target, user=False).read_bytes() == before


_CANARY = "CANARY-5938-not-for-config"


def _secret_document() -> dict:
    """A package whose runtime argument and environment carry a secret reference."""
    document = _document([])
    package = document["packages"][0]
    package["runtimeArguments"] = [{"type": "named", "name": "--token", "value": "${API_TOKEN}"}]
    package["environmentVariables"] = [{"name": "API_TOKEN", "isSecret": True, "isRequired": True}]
    return document


# Antigravity expands no references, so its user file carries the resolved value and
# its project file skips such a server (#5911); both are unchanged from v0.40.2.
_SECRET_ENV = {"gemini": "${API_TOKEN}", "antigravity": _CANARY}


@pytest.mark.parametrize(("target", "user"), [("gemini", False), ("antigravity", True)])
def test_a_secret_reference_in_launcher_arguments_is_written_as_before(
    scene: HarnessScene, target: str, user: bool
) -> None:
    """Not a regression: the launcher owner writes a secret-shaped argument and its
    environment entry byte-for-byte as v0.40.2 did, and the value set in the
    environment is printed nowhere and inlined nowhere it was not before."""
    scene.env["API_TOKEN"] = _CANARY
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_secret_document())
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    assert _CANARY not in result.stdout + result.stderr, describe(result)
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["command"] == "npx", entry
    assert entry["args"] == ["-y", _PACKAGE, "--token", "${API_TOKEN}"], entry
    assert entry["env"] == {"API_TOKEN": _SECRET_ENV[target]}, entry
    lock = (scene.home if user else scene.project) / ".apm" / "apm.lock.yaml"
    project_lock = scene.project / "apm.lock.yaml"
    for path in (lock, project_lock):
        assert not path.exists() or _CANARY not in path.read_text(encoding="utf-8"), path
