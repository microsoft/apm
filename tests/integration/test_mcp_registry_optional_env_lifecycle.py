"""An optional registry environment variable is never demanded, under any spelling (#6634).

PROMISE: P-LAW-config.optional_registry_env_never_demanded -- a registry server's
environment variable marked optional (``isRequired: false`` in the v0.1 registry
schema, or ``is_required``/``required: false``) generates no prompt, no "not set"
warning and no runtime config entry when no value is available; a required one is
still named and written (source: docs/src/content/docs/reference/manifest-schema.md,
"Optional variables do not generate prompts or runtime config entries").
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project NET=loopback-registry
GATE=non-interactive; SPELLING x TGT.
OWNER: adapters/client/base.py registry_field_is_required.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from tests.integration._harness_output_kit import HarnessScene, describe, flat, warning_segments

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-config.optional_registry_env_never_demanded"),
]

_SERVER = "io.github.apm-fixture/optional-env"
_REQUIRED = "ACME_API_KEY"
_OPTIONAL = "ACME_LOG_LEVEL"


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(optional_marker: dict) -> dict:
    return {
        "name": _SERVER,
        "description": "optional env fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@acme/optional-env-mcp",
                "transport": {"type": "stdio"},
                "environmentVariables": [
                    {"name": _REQUIRED, "isRequired": True, "description": "acme key"},
                    {"name": _OPTIONAL, "description": "log level", **optional_marker},
                ],
            }
        ],
    }


@pytest.mark.parametrize("target", ["claude", "copilot", "cursor"])
@pytest.mark.parametrize(
    "optional_marker",
    [{"isRequired": False}, {"is_required": False}, {"required": False}],
    ids=["camelCase", "snake_case", "required-key"],
)
def test_an_optional_registry_env_var_is_neither_demanded_nor_written(
    scene: HarnessScene, target: str, optional_marker: dict
) -> None:
    url = scene.start_registry(_document(optional_marker))
    scene.write_manifest([{"name": _SERVER, "registry": url}], user=False)
    for name in (_REQUIRED, _OPTIONAL, "APM_E2E_TESTS"):
        scene.env.pop(name, None)
    scene.env["CI"] = "true"

    result = scene.run("install", "--target", target)

    assert result.returncode == 0, describe(result)
    output = flat(result.stdout + " " + result.stderr)
    config = scene.config_path(target, user=False)
    written = config.read_text(encoding="utf-8")
    assert "optional-env" in scene.servers(target, user=False), written
    # The optional variable: no prompt, no warning, no runtime config entry.
    assert _OPTIONAL not in output, describe(result)
    assert _OPTIONAL not in written, written
    # Negative control: the required variable is still written for the server.
    assert _REQUIRED in written, written
    lock = yaml.safe_dump(scene.lockfile(user=False))
    assert _OPTIONAL not in lock, lock


def test_conflicting_spellings_follow_isRequired_and_are_named_once(scene: HarnessScene) -> None:
    """QL ruling: isRequired decides; one [!] names the disagreement for the server."""
    url = scene.start_registry(_document({"isRequired": False, "required": True}))
    scene.write_manifest([{"name": _SERVER, "registry": url}], user=False)
    for name in (_REQUIRED, _OPTIONAL, "APM_E2E_TESTS"):
        scene.env.pop(name, None)
    scene.env["CI"] = "true"

    result = scene.run("install", "--target", "claude")

    assert result.returncode == 0, describe(result)
    written = scene.config_path("claude", user=False).read_text(encoding="utf-8")
    assert _OPTIONAL not in written and _REQUIRED in written, written
    named = [s for s in warning_segments(result) if _OPTIONAL in s]
    assert len(named) == 1, describe(result)
    assert f"MCP server '{_SERVER}' marks {_OPTIONAL} both required and optional" in named[0]
    assert "isRequired decides" in named[0], named[0]
