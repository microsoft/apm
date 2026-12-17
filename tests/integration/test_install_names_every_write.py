"""``apm install`` names every project file it writes, once (#6756, journey oracle O6).

A Claude merge hook writes ``.claude/settings.json`` and its ownership sidecar
``.claude/apm-hooks.json``; a self-defined MCP server for Cursor writes
``.cursor/mcp.json``. The output named only the settings file and no Cursor
config. A no-op install names neither, since it changes neither. The real
``apm install`` runs through Click's ``CliRunner`` on a local package and a
self-defined server, so nothing is fetched.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.models.apm_package import clear_apm_yml_cache

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_PATCH_UPDATES = "apm_cli.commands._helpers.check_for_updates"
_HOOK = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/guard.sh"}]}
        ]
    }
}


@pytest.fixture(autouse=True)
def _clear_package_cache():
    clear_apm_yml_cache()
    yield
    clear_apm_yml_cache()


def _project(root: Path, targets: list[str], **dependencies: list) -> Path:
    project = root / "consumer"
    project.mkdir()
    manifest = {"name": "consumer", "version": "1.0.0", "targets": targets}
    manifest["dependencies"] = dependencies
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    return project


def _hook_package(project: Path) -> str:
    package = project / "packages" / "guard"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "apm.yml").write_text("name: guard\nversion: 1.0.0\n", "utf-8")
    (package / ".apm" / "hooks" / "pre.json").write_text(json.dumps(_HOOK), "utf-8")
    # The script the hook runs ships with the package, so the hook integrates.
    (package / ".apm" / "hooks" / "scripts").mkdir()
    (package / ".apm" / "hooks" / "scripts" / "guard.sh").write_text("#!/bin/sh\nexit 0\n", "utf-8")
    return "./packages/guard"


def _install(project: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.chdir(project)
    clear_apm_yml_cache()
    with patch(_PATCH_UPDATES, return_value=None):
        result = CliRunner().invoke(cli, ["install", "--no-policy"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result.output


def test_install_names_the_claude_hook_sidecar_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, ["claude"])
    manifest = yaml.safe_load((project / "apm.yml").read_text("utf-8"))
    manifest["dependencies"] = {"apm": [_hook_package(project)]}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")

    output = _install(project, monkeypatch)

    assert (project / ".claude" / "apm-hooks.json").is_file()
    assert "Hook script not found" not in output, output
    # The one install tree line names the merged config and its sidecar together.
    assert "integrated -> .claude/settings.json, .claude/apm-hooks.json" in output, output
    assert output.isascii()

    again = _install(project, monkeypatch)
    assert ".claude/apm-hooks.json" not in again, again

    # A sidecar-only rewrite (settings unchanged) is still a write: named once.
    sidecar = project / ".claude" / "apm-hooks.json"
    sidecar.write_text(json.dumps(json.loads(sidecar.read_text("utf-8"))), "utf-8")
    rewrite = _install(project, monkeypatch)
    assert "Hook script not found" not in rewrite, rewrite
    assert rewrite.count(".claude/apm-hooks.json") == 1, rewrite
    assert "hook state updated -> .claude/apm-hooks.json" in rewrite, rewrite
    assert "hook integrated" not in rewrite, rewrite
    assert ".claude/apm-hooks.json" not in _install(project, monkeypatch)  # a true no-op


def test_install_names_the_cursor_mcp_config_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = {"name": "echo-srv", "registry": False, "transport": "stdio", "command": "echo"}
    project = _project(tmp_path, ["cursor"], mcp=[server])

    output = _install(project, monkeypatch)

    assert "echo-srv" in (project / ".cursor" / "mcp.json").read_text("utf-8")
    assert "|     +- wrote: .cursor/mcp.json (Cursor)" in output, output
    assert output.isascii()

    again = _install(project, monkeypatch)  # the server already matches: no write
    assert ".cursor/mcp.json" not in again, again
    assert "+- wrote:" not in again, again
