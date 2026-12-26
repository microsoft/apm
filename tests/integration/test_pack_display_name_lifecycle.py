"""APMLifecycle: an apm.yml displayName reaches each packed manifest in its host's field (#3076).

PROMISE: P-OWN-pack-plugin-manifests, P-OWN-marketplace-metadata-enrichment,
P-OWN-agent-plugin-v1-contract -- ``apm pack`` writes an optional top-level
``displayName`` as ``displayName`` in the Claude ``plugin.json`` (bundle and
``.claude-plugin``) and as ``interface.displayName`` in ``.codex-plugin/plugin.json``;
a package's own ``displayName`` becomes its Claude marketplace entry's ``displayName``.
The Copilot manifest and an Agent Plugin bundle carry none, and without the key every
output is byte-identical (source: issue #3076 accepted scope, docs
reference/manifest-schema.md 3.16).
CELL: OP=pack SRC=local TGT=claude+copilot+codex FORMAT=claude-plugin|agent-plugin
DISPLAYNAME=set|absent MARKETPLACE=local-package
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-OWN-pack-plugin-manifests",
        "P-OWN-marketplace-metadata-enrichment",
        "P-OWN-agent-plugin-v1-contract",
    ),
]

_TITLE = "Acme Review Tools"
_ENTRY_TITLE = "Review Kit"
_UNKNOWN_KEY = "Unknown top-level key"
_BUNDLE = "build/acme-review-tools-1.0.0/plugin.json"
_CLAUDE = ".claude-plugin/plugin.json"
_CODEX = ".codex-plugin/plugin.json"
_COPILOT = ".github/plugin/plugin.json"
_MARKETPLACE = ".claude-plugin/marketplace.json"
_IDENTITY = {
    "name": "acme-review-tools",
    "version": "1.0.0",
    "description": "Review helpers",
    "author": {"name": "Jane"},
    "license": "MIT",
}


def _marketplace(**entry: str) -> dict:
    return {
        "name": "acme-review-tools",
        "owner": {"name": "Acme"},
        "plugins": [{"name": "review", **entry, "version": "2.0.0", "source": "./plugins/review"}],
    }


def _producer(world: MarketplacePackWorld, *, display_name: bool) -> Path:
    root = world.isolated.work_root / "producer"
    title = f"displayName: {_TITLE}\n" if display_name else ""
    entry_title = f"displayName: {_ENTRY_TITLE}\n" if display_name else ""
    write(
        root / "apm.yml",
        f"name: acme-review-tools\n{title}version: 1.0.0\ndescription: Review helpers\n"
        "author: Jane\nlicense: MIT\ntargets: [claude, copilot, codex]\n"
        "dependencies:\n  apm: []\n"
        "marketplace:\n  owner:\n    name: Acme\n  packages:\n"
        "    - name: review\n      source: ./plugins/review\n",
    )
    write(root / "plugins" / "review" / "apm.yml", f"name: review\n{entry_title}version: 2.0.0\n")
    return root


def _json_outputs(root: Path) -> dict[str, bytes]:
    return {rel: data for rel, data in tree_bytes(root).items() if rel.endswith(".json")}


def test_a_display_name_reaches_each_host_field_and_nothing_else(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world, display_name=True)

    result = world.apm(producer, "pack")
    packed = output(result)
    assert result.returncode == 0, packed

    assert _UNKNOWN_KEY not in packed, packed
    documents = {rel: json.loads(data) for rel, data in _json_outputs(producer).items()}
    assert documents == {
        _BUNDLE: {**_IDENTITY, "displayName": _TITLE},
        _CLAUDE: {**_IDENTITY, "displayName": _TITLE},
        _CODEX: {**_IDENTITY, "interface": {"displayName": _TITLE}},
        _COPILOT: _IDENTITY,
        _MARKETPLACE: _marketplace(displayName=_ENTRY_TITLE),
    }, packed


def test_without_a_display_name_every_output_is_byte_identical(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world, display_name=False)

    result = world.apm(producer, "pack")
    packed = output(result)
    assert result.returncode == 0, packed

    manifest = json.dumps(_IDENTITY, indent=2).encode()
    assert _json_outputs(producer) == {
        _BUNDLE: manifest,
        _CLAUDE: manifest + b"\n",
        _CODEX: manifest + b"\n",
        _COPILOT: manifest + b"\n",
        _MARKETPLACE: json.dumps(_marketplace(), indent=2).encode() + b"\n",
    }, packed


def test_an_agent_plugin_bundle_carries_no_display_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    root = world.isolated.work_root / "agent"
    write(
        root / "apm.yml",
        f"name: agent-pack\ndisplayName: {_TITLE}\nversion: 1.0.0\ndescription: d\nlicense: MIT\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "demo" / "SKILL.md", skill_md("demo"))

    packed = output(world.apm(root, "pack", "--format", "agent-plugin"))

    assert _UNKNOWN_KEY not in packed, packed
    manifest = json.loads((root / "build" / "agent-pack-1.0.0" / "plugin.json").read_bytes())
    assert "displayName" not in manifest, packed
