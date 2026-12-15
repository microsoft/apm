"""A personal Claude writes MCP servers to Claude's local scope in ~/.claude.json (#5955).

The file is the user's own and holds auth state: only this project's
``mcpServers`` change, the file keeps its style and mode, a concurrent write by
Claude is never clobbered, and an unparseable file is refused unchanged.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from apm_cli.adapters.client import claude as claude_module
from apm_cli.factory import ClientFactory
from apm_cli.install import harness_overlay as overlay

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_SERVER = {"srv": {"command": "echo", "args": ["hi"]}}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "claude-home"
    config.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    project = tmp_path / "project"
    project.mkdir()
    overlay._RUN_PERSONAL[0] = frozenset({"claude"})
    adapter = ClientFactory.create_client("claude", project_root=project)
    yield config / ".claude.json", project, adapter
    overlay._RUN_PERSONAL[0] = frozenset()


def _rich(project: Path) -> dict:
    return {
        "numStartups": 42,
        "oauthAccount": {"accountUuid": "0000", "emailAddress": "dev@example.invalid"},
        "mcpServers": {"user-wide": {"command": "uvx", "args": ["tool"]}},
        "projects": {
            "/elsewhere/other": {"mcpServers": {"theirs": {"command": "node"}}, "x": [1, 2]},
            str(project.resolve()): {"allowedTools": ["Bash(ls)"], "note": "caf\u00e9"},
        },
        "tipsHistory": {"a": 1},
    }


def _write(path: Path, data: dict, mode: int = 0o640) -> str:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return text


def test_only_this_projects_mcp_servers_change_and_every_other_byte_stays(world) -> None:
    path, project, adapter = world
    original = _write(path, _rich(project))

    assert adapter.update_config(dict(_SERVER)) is True

    after = json.loads(path.read_text(encoding="utf-8"))
    servers = after["projects"][str(project.resolve())].pop("mcpServers")
    assert set(servers) == {"srv"}
    assert json.dumps(after, indent=2, ensure_ascii=False) + "\n" == original
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_an_unparseable_file_is_refused_and_keeps_its_bytes(world) -> None:
    path, _project, adapter = world
    path.write_text('{"oauthAccount": {"token": "s3cret"', encoding="utf-8")
    before = path.read_bytes()

    assert adapter.update_config(dict(_SERVER)) is False

    assert path.read_bytes() == before


def test_a_concurrent_write_is_kept_and_the_merge_retries(world, monkeypatch) -> None:
    path, project, adapter = world
    _write(path, _rich(project))
    real = claude_module.json_config_text
    writes = []

    def claude_writes_meanwhile(*args, **kwargs):
        if not writes:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["numStartups"] = 43
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            writes.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(claude_module, "json_config_text", claude_writes_meanwhile)

    assert adapter.update_config(dict(_SERVER)) is True

    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["numStartups"] == 43
    assert "srv" in after["projects"][str(project.resolve())]["mcpServers"]


def test_a_file_that_keeps_changing_is_refused_naming_only_the_path(
    world, monkeypatch, caplog
) -> None:
    path, project, adapter = world
    _write(path, _rich(project))
    real = claude_module.json_config_text

    def claude_always_writes(*args, **kwargs):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["numStartups"] += 1
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(claude_module, "json_config_text", claude_always_writes)

    assert adapter.update_config(dict(_SERVER)) is False

    after = json.loads(path.read_text(encoding="utf-8"))
    assert "mcpServers" not in after["projects"][str(project.resolve())]
    assert "dev@example.invalid" not in caplog.text


def test_project_scope_is_unchanged_when_claude_is_the_teams(world) -> None:
    path, project, _adapter = world
    overlay._RUN_PERSONAL[0] = frozenset()
    (project / ".claude").mkdir()
    adapter = ClientFactory.create_client("claude", project_root=project)

    assert adapter.update_config(dict(_SERVER)) is True

    assert "srv" in json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert not path.exists()
