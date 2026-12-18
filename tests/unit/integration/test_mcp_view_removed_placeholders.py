"""The MCP view holds back an authored ``<VAR>`` server, never a plugin's own (#6297).

These cells read the view's return value (component cells live in
``test_mcp_config_view.py``, whose helpers they reuse).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.mcp_config_view import (
    CurrentMcpConfigView,
    _collect_transitive_compat,
)
from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.security.trust import McpAdmission
from tests.unit.integration.test_mcp_config_view import (
    _local_plugin_lock,
    _RecordingLogger,
    _write_local_claude_plugin,
    _write_manifest,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]


_ANGLE_AUTHORED = {
    "name": "authored",
    "registry": False,
    "transport": "stdio",
    "command": "echo",
    "env": {"TOK": "<TOKEN>"},
}


def test_authored_angle_server_is_held_back_despite_a_plugin_lock_row(tmp_path: Path) -> None:
    """#6297: provenance is the selected manifest's, not the lock row's package type.

    A local plugin source that now ships its own apm.yml is read as authored even
    while its lock row still says marketplace_plugin; its <VAR> server is held back.
    """
    root = _write_manifest(tmp_path, name="consumer")
    modules = _write_local_claude_plugin(tmp_path / "plug", synthesized_mcp=None)
    _write_manifest(tmp_path / "plug", name="plug", mcp=[_ANGLE_AUTHORED])
    logger = _RecordingLogger()

    view = CurrentMcpConfigView.derive(
        root,
        _local_plugin_lock("./plug"),
        modules,
        admission=McpAdmission(None, one_off=True),
        logger=logger,
    )

    assert "authored" not in view.configs
    assert [m for m in logger.warning_messages if "Held back MCP server 'authored'" in m]


def _write_plugin_with_angle_mcp(directory: Path) -> None:
    """A Claude plugin whose own .mcp.json carries <PTOKEN>, normalized in place."""
    from apm_cli.deps.plugin_parser import normalize_plugin_directory

    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugin.json").write_text(json.dumps({"name": "plug"}), encoding="utf-8")
    (directory / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"fromplugin": {"command": "echo", "env": {"T": "<PTOKEN>"}}}}),
        encoding="utf-8",
    )
    normalize_plugin_directory(directory, directory / "plugin.json")


def test_plugin_declared_angle_text_is_not_held_back_without_a_lock(tmp_path: Path) -> None:
    """#6297: a synthesized plugin manifest is the plugin's syntax, not apm.yml's."""
    modules = tmp_path / "apm_modules"
    _write_plugin_with_angle_mcp(modules / "acme" / "plug")

    dependencies = _collect_transitive_compat(modules, None, True, logger=None, diagnostics=None)

    assert [dependency.name for dependency in dependencies] == ["fromplugin"]


def test_a_manifestless_claude_plugin_server_is_not_held_back(tmp_path: Path) -> None:
    """#6297: a Claude plugin with .claude-plugin/ and .mcp.json but no plugin.json is
    still a plugin; normalization synthesizes its server, so <PTOKEN> is its syntax."""
    from apm_cli.deps.plugin_parser import normalize_plugin_directory

    package = tmp_path / "apm_modules" / "acme" / "plug"
    (package / ".claude-plugin").mkdir(parents=True)
    (package / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"fromplugin": {"command": "echo", "env": {"T": "<PTOKEN>"}}}}),
        encoding="utf-8",
    )
    normalize_plugin_directory(package, None)
    clear_apm_yml_cache()

    dependencies = _collect_transitive_compat(
        tmp_path / "apm_modules", None, True, logger=None, diagnostics=None
    )

    assert [dependency.name for dependency in dependencies] == ["fromplugin"]


def test_authored_server_beside_plugin_files_is_still_held_back(tmp_path: Path) -> None:
    """#6297: plugin files exempt only the declarations they produce, never an authored one."""
    modules = tmp_path / "apm_modules"
    package = modules / "acme" / "plug"
    _write_plugin_with_angle_mcp(package)
    data = yaml.safe_load((package / "apm.yml").read_text(encoding="utf-8"))
    data["dependencies"]["mcp"].append(_ANGLE_AUTHORED)
    (package / "apm.yml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    clear_apm_yml_cache()

    dependencies = _collect_transitive_compat(modules, None, True, logger=None, diagnostics=None)

    assert [dependency.name for dependency in dependencies] == ["fromplugin"]
