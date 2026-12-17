"""``apm install <claude-plugin bundle>`` writes no LSP server run from the plugin root.

PROMISE: #6823 approved scope (record 7790285915) -- a direct bundle install never
writes an unresolved ``${CLAUDE_PLUGIN_ROOT}``. The MCP twin lives in
``test_claude_plugin_bundle_install_lifecycle.py``; this is the LSP cell: even an
approved bundle LSP server run from the plugin root is skipped and named, never
written with the variable unresolved.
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
    (source / "apm.yml").write_text(
        "name: rh-lsp\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        f"dependencies:\n  apm: []\n  lsp:\n    - {json.dumps(server)}\n",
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
    argv = ("install", "--no-policy", "--target", "claude", str(bundle))

    first = world.apm(project, *argv)
    assert first.returncode == 0, _evidence(first)
    for key in _APPROVE.findall(first.stdout + first.stderr):  # approve whatever it parks
        approved = world.apm(project, "approve", key)
        assert approved.returncode == 0, _evidence(approved)
    result = world.apm(project, *argv)

    assert result.returncode == 0, _evidence(result)
    said = first.stdout + first.stderr + result.stdout + result.stderr
    assert "Skipped LSP server 'pack-lsp'" in said, _evidence(result)
    assert f"it runs from {_VARIABLE}, which only a registered Claude plugin sets" in said
    assert _unresolved(project) == [], (_unresolved(project), _evidence(result))
    assert (project / ".claude" / "skills" / "s" / "SKILL.md").is_file(), _evidence(result)
