"""A local bundle that changes route for Claude leaves nothing of the old route (#6826).

One slug, two versions. A version whose MCP server and hook do not reference
``${CLAUDE_PLUGIN_ROOT}`` takes the loose route (its MCP server wired into the
project's ``.mcp.json``); a version that does is registered as a native plugin.
Upgrading loose -> native retires the loose MCP entry the bundle owned; switching
native -> loose retires the native registration. Either way Claude loads one route.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _SERVER,
    _VARIABLE,
    _evidence,
    _registered,
    _Scope,
    _World,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_PLUGIN = "rh-pack"


def _pack(world: _World, version: str, *, rooted: bool) -> tuple[Path, str]:
    """``rh-pack`` at *version*: its MCP server and hook run from the plugin root or not."""
    source = world.work / f"source-{version}"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / ".apm" / "skills" / "s" / "server.js").write_text("// server\n", "utf-8")
    if rooted:  # a plugin-root hook, as the native world packs it
        (source / "scripts").mkdir()
        (source / "scripts" / "start.sh").write_text("#!/bin/sh\necho hi\n", "utf-8")
        (source / "scripts" / "start.sh").chmod(0o755)
        (source / ".apm" / "hooks").mkdir(parents=True)
        hook = {"type": "command", "command": f"{_VARIABLE}/scripts/start.sh"}
        (source / ".apm" / "hooks" / "start.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8"
        )
    script = f"{_VARIABLE}/skills/s/server.js" if rooted else "server.js"
    server = {
        "name": _SERVER,
        "registry": False,
        "transport": "stdio",
        "command": "node",
        "args": [script],
    }
    (source / "apm.yml").write_text(
        f"name: {_PLUGIN}\nversion: {version}\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
        f"    - {json.dumps(server)}\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{_PLUGIN}-*"))
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def _loose_servers(scope: _Scope) -> dict:
    config = scope.root / ".mcp.json"
    if not config.is_file():
        return {}
    return json.loads(config.read_text(encoding="utf-8")).get("mcpServers") or {}


def _grant(scope: _Scope, *keys: str) -> None:
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    manifest = load_yaml(scope.manifest)
    manifest["executables"] = {"allow": {key: {"hooks": True, "mcp": True} for key in keys}}
    dump_yaml(manifest, scope.manifest)


def test_a_loose_to_native_upgrade_retires_the_loose_mcp_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GSPxK: the loose MCP entry the bundle wired does not outlive the native upgrade."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    loose, loose_key = _pack(scope.world, "1.0.0", rooted=False)
    native, native_key = _pack(scope.world, "2.0.0", rooted=True)
    _grant(scope, loose_key, native_key)
    first = scope.install(loose)
    assert first.returncode == 0, _evidence(first)
    assert _SERVER in _loose_servers(scope), _evidence(first)
    assert _registered(scope.settings) is None, _evidence(first)

    upgrade = scope.install(native)

    assert upgrade.returncode == 0, _evidence(upgrade)
    assert _registered(scope.settings) is not None, _evidence(upgrade)
    assert _SERVER not in _loose_servers(scope), _evidence(upgrade)


def test_a_native_to_loose_switch_retires_the_native_registration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GSPx7: the old native plugin is not left registered beside the loose route."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    native, native_key = _pack(scope.world, "1.0.0", rooted=True)
    loose, loose_key = _pack(scope.world, "2.0.0", rooted=False)
    _grant(scope, native_key, loose_key)
    first = scope.install(native)
    assert first.returncode == 0, _evidence(first)
    assert _registered(scope.settings) is not None, _evidence(first)

    switch = scope.install(loose)

    assert switch.returncode == 0, _evidence(switch)
    assert _SERVER in _loose_servers(scope), _evidence(switch)
    assert _registered(scope.settings) is None, _evidence(switch)


def test_a_refused_native_upgrade_keeps_the_loose_mcp_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6826 Copilot (handler:466): a loose -> native upgrade that the native route refuses
    (an unowned plugin folder already holds the name) is refused before the loose MCP
    entry is retired, so the working server stays and nothing native is written."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    loose, loose_key = _pack(scope.world, "1.0.0", rooted=False)
    native, native_key = _pack(scope.world, "2.0.0", rooted=True)
    _grant(scope, loose_key, native_key)
    first = scope.install(loose)
    assert first.returncode == 0, _evidence(first)
    before = _loose_servers(scope)
    assert _SERVER in before, _evidence(first)
    unowned = scope.root / ".agents" / "bundle-plugins" / _PLUGIN / "NOTES.md"
    unowned.parent.mkdir(parents=True)
    unowned.write_bytes(b"mine\n")

    upgrade = scope.install(native)

    assert upgrade.returncode != 0, _evidence(upgrade)
    assert _loose_servers(scope) == before, _evidence(upgrade)
    assert _registered(scope.settings) is None, _evidence(upgrade)
    assert unowned.read_bytes() == b"mine\n", _evidence(upgrade)
