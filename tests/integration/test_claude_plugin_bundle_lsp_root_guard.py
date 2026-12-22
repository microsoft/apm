"""``apm install <claude-plugin bundle>`` writes no LSP server run from the plugin root.

PROMISE: #6823 approved scope (record 7790285915) -- a direct bundle install never
writes an unresolved ``${CLAUDE_PLUGIN_ROOT}``. The MCP twin lives in
``test_claude_plugin_bundle_install_lifecycle.py``; this is the LSP cell: even an
approved bundle LSP server run from the plugin root is skipped and named, never
written with the variable unresolved. A bundle MCP server the route cannot read
(a url without a type) is likewise named, never dropped silently (#6826 FZzyI).

D6 = B: Claude targets take the native route; the loose route's contract is proven on
Copilot, so these cells install with ``--target copilot``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_install_lifecycle import (
    _VARIABLE,
    _evidence,
    _unresolved,
    _World,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_APPROVE = re.compile(r"apm approve '([^']+)'")


def _lsp_bundle(world: _World) -> Path:
    source = world.work / "lsp-source"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    server = {
        "name": "pack-lsp",
        "command": "node",
        "args": [f"{_VARIABLE}/skills/s/server.js"],
        "extensionToLanguage": {".fixture": "fixture"},
    }
    # A valid server beside it, so the install parks for a real approval (#6826 FcJIw).
    valid = {
        "name": "ok-lsp",
        "command": "node",
        "args": ["ok-server.js"],
        "extensionToLanguage": {".okfixture": "okfixture"},
    }
    (source / "apm.yml").write_text(
        "name: rh-lsp\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        f"dependencies:\n  apm: []\n  lsp:\n    - {json.dumps(server)}\n"
        f"    - {json.dumps(valid)}\n",
        encoding="utf-8",
    )
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob("rh-lsp-*"))
    assert _VARIABLE in (bundle / ".lsp.json").read_text(encoding="utf-8")
    return bundle


def test_an_approved_plugin_root_lsp_server_is_skipped_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path / "world", apm_binary_path)
    bundle = _lsp_bundle(world)
    project = world.project("consumer")
    # The executables gate is opt-in (executables: {} turns it on), so the valid
    # server parks for a real approval instead of deploying with the gate off.
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "executables: {}\n", "utf-8")
    argv = ("install", "--no-policy", "--target", "copilot", str(bundle))

    first = world.apm(project, *argv)
    assert first.returncode == 0, _evidence(first)
    keys = _APPROVE.findall(first.stdout + first.stderr)
    assert keys, _evidence(first)  # the valid server parks: the approval is real
    for key in keys:
        approved = world.apm(project, "approve", key)
        assert approved.returncode == 0, _evidence(approved)
    result = world.apm(project, *argv)

    assert result.returncode == 0, _evidence(result)
    said = result.stdout + result.stderr  # the approved install alone
    assert "Skipped LSP server 'pack-lsp'" in said, _evidence(result)
    assert f"it runs from {_VARIABLE}, which only a registered Claude plugin sets" in said
    written = project / ".github" / "lsp.json"
    config = written.read_text(encoding="utf-8")
    assert "ok-lsp" in config, (config, _evidence(result))
    assert "pack-lsp" not in config, config
    assert _unresolved(project) == [], (_unresolved(project), _evidence(result))
    assert (project / ".agents" / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)


@pytest.mark.parametrize("shape", ["packed", "plugin-folder"])
def test_a_type_less_command_server_in_a_bundle_installs_as_stdio(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """A bundle server with a command and no type is stdio, as the declared plugin
    parser reads it, and the Copilot config records it with ``"type": "stdio"``; a url
    without a type is not inferred (#6826). A lockless plugin folder reads it alike."""
    world = _World(tmp_path / "world", apm_binary_path)
    source = world.work / "url-source"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\n# s\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        "name: rh-url\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    servers = {
        "cmd-only": {"command": "node", "args": ["server.js"]},
        "url-only": {"url": "https://example.com/mcp"},
    }
    (source / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
    if shape == "packed":
        for args in (
            ("install", "--no-policy"),
            ("pack", "--format", "claude-plugin", "-o", "dist"),
        ):
            assert world.apm(source, *args).returncode == 0
        (bundle,) = sorted((source / "dist").glob("rh-url-*"))
    else:  # a lockless local bundle: a root plugin.json, no apm.yml, no apm.lock.yaml
        bundle = world.work / "rh-url-plugin"
        bundle.mkdir(parents=True)
        (bundle / "plugin.json").write_text(
            json.dumps({"name": "rh-url", "version": "1.0.0"}), "utf-8"
        )
        (bundle / "skills" / "s").mkdir(parents=True)
        (bundle / "skills" / "s" / "SKILL.md").write_text(
            "---\nname: s\ndescription: d\n---\n# s\n", encoding="utf-8"
        )
        (bundle / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
        assert not (bundle / "apm.lock.yaml").exists()
    project = world.project("consumer")

    result = world.apm(project, "install", "--no-policy", "--target", "copilot", str(bundle))

    assert result.returncode == 0, _evidence(result)
    written = project / ".mcp.json"
    assert written.is_file(), _evidence(result)
    deployed = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
    assert deployed["cmd-only"]["command"] == "node", deployed
    assert deployed["cmd-only"]["args"] == ["server.js"], deployed
    assert deployed["cmd-only"].get("type") == "stdio", deployed
    assert "url-only" not in deployed, deployed
