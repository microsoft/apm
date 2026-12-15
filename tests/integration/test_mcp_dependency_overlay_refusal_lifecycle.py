"""A dependency overlay on a registry MCP server is checked in every header form.

PROMISE: P-OWN-mcp-env-reference -- a dependency-supplied value that a harness
would execute is refused by name and nothing is written; ``--frozen`` replays
the same install green (source: src/apm_cli/mcp_env_reference.py; #5773).

A local MCP Registry v0.1 endpoint publishes the server; a local dependency
package overlays it. Real ``apm`` binary, temp HOME, no network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from tests.integration._harness_output_kit import (
    HarnessScene,
    describe,
    registry_document,
    warning_segments,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

_REGISTRY_NAME = "io.github.apm-fixture/overlay-fixture"
_SHORT_NAME = "overlay-fixture"
_TARGETS = ("copilot", "cursor", "codex", "gemini")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _dependency(scene: HarnessScene, registry: str, **overlay: object) -> Path:
    root = scene.isolated.work_root / "dep"
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / ".apm" / "instructions" / "x.instructions.md").write_text("# x\n", "utf-8")
    manifest = {
        "name": "dep",
        "version": "1.0.0",
        "dependencies": {"mcp": [{"name": _REGISTRY_NAME, "registry": registry, **overlay}]},
    }
    (root / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    return root


def test_mapping_form_headers_refuse_a_dependency_exec_value_and_replay_frozen(
    scene: HarnessScene,
) -> None:
    document = registry_document(_REGISTRY_NAME, "https://mcp.example.invalid/mcp", transport=None)
    document["remotes"][0]["headers"] = {"X-Base": "base"}
    registry = scene.start_registry(document)
    dep = _dependency(scene, registry, headers={"X-Key": "!value"})
    scene.write_manifest([], user=False, dependencies={"apm": [dep.as_posix()]})
    targets = ",".join(_TARGETS)

    installed = scene.run("install", "--no-policy", "--target", targets)

    assert installed.returncode == 0, describe(installed)
    named = [s for s in warning_segments(installed) if "headers.X-Key" in s]
    assert len(named) == 1, describe(installed)
    assert "Traceback" not in installed.stdout + installed.stderr, describe(installed)
    for harness in _TARGETS:
        assert _SHORT_NAME not in scene.servers(harness, user=False), harness
        assert harness not in scene.claimed_runtimes(_REGISTRY_NAME, user=False), harness
    lock = (scene.project / "apm.lock.yaml").read_bytes()

    frozen = scene.run("install", "--no-policy", "--frozen", "--target", targets)

    assert frozen.returncode == 0, describe(frozen)
    assert (scene.project / "apm.lock.yaml").read_bytes() == lock
    for harness in _TARGETS:
        assert _SHORT_NAME not in scene.servers(harness, user=False), harness


def test_frozen_replays_a_registry_server_skipped_for_its_env_overlay(scene: HarnessScene) -> None:
    document = registry_document(_REGISTRY_NAME, "https://mcp.example.invalid/mcp", transport=None)
    dep = _dependency(scene, scene.start_registry(document), env={"K": "!value"})
    scene.write_manifest([], user=False, dependencies={"apm": [dep.as_posix()]})
    targets = ",".join(_TARGETS)
    installed = scene.run("install", "--no-policy", "--target", targets)
    assert installed.returncode == 0, describe(installed)
    assert len([s for s in warning_segments(installed) if "env.K" in s]) == 1, describe(installed)
    lock = (scene.project / "apm.lock.yaml").read_bytes()

    frozen = scene.run("install", "--no-policy", "--frozen", "--target", targets)

    assert frozen.returncode == 0, describe(frozen)
    assert (scene.project / "apm.lock.yaml").read_bytes() == lock
    for harness in _TARGETS:
        assert _SHORT_NAME not in scene.servers(harness, user=False), harness
