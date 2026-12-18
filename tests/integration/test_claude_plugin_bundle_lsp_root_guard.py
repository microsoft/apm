"""``apm install <claude-plugin bundle>`` writes no LSP server run from the plugin root.

PROMISE: #6823 approved scope (record 7790285915) -- a direct bundle install never
writes an unresolved ``${CLAUDE_PLUGIN_ROOT}``. The MCP twin lives in
``test_claude_plugin_bundle_install_lifecycle.py``; this is the LSP cell: even an
approved bundle LSP server run from the plugin root is skipped and named, never
written with the variable unresolved. A bundle MCP server the route cannot read
(a url without a type) is likewise named, never dropped silently (#6826 FZzyI).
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
    argv = ("install", "--no-policy", "--target", "claude", str(bundle))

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
    written = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
    config = written.read_text(encoding="utf-8")
    assert "ok-lsp" in config, (config, _evidence(result))
    assert "pack-lsp" not in config, config
    assert _unresolved(project) == [], (_unresolved(project), _evidence(result))
    assert (project / ".claude" / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)


def test_a_bundle_mcp_server_the_route_cannot_read_is_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path / "world", apm_binary_path)
    source = world.work / "url-source"
    (source / ".apm" / "skills" / "s").mkdir(parents=True)
    (source / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8"
    )
    (source / "apm.yml").write_text(
        "name: rh-url\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    servers = {
        "url-only": {"url": "https://example.com/mcp"},
        "frag": {"type": "sse", "url": "http://example.com/#frag"},
        "no-url": {"type": "http"},
        # #6826 FfeCK, FfeDC: a declaration that is no object, and a url urlparse rejects.
        "not-object": ["node", "server.js"],
        "bad-url": {"type": "http", "url": "http://[bad"},
    }
    (source / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        assert world.apm(source, *args).returncode == 0
    (bundle,) = sorted((source / "dist").glob("rh-url-*"))
    assert set(json.loads((bundle / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]) == set(
        servers
    )
    project = world.project("consumer")

    result = world.apm(project, "install", "--no-policy", "--target", "claude", str(bundle))

    assert result.returncode == 0, _evidence(result)
    # Each server the bundle declares but the route cannot read is named once, with why.
    reasons = {
        "url-only": 'it declares a url without a type; add "type": "http" to it',
        "frag": "its url carries credentials or a fragment",
        "no-url": "its http url is missing or not an http(s) URL",
        "not-object": "its declaration must be an object",
        "bad-url": "its http url is missing or not an http(s) URL",
    }
    for name, why in reasons.items():
        named = [ln for ln in result.stdout.splitlines() if f"Skipped MCP server '{name}'" in ln]
        assert len(named) == 1, _evidence(result)
        assert why in named[0], named
