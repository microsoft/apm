"""``scan(ctx)``: one native inventory over every selected harness's documented locations."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.lens import model
from apm_cli.lens.readers import NativeScan, scan
from apm_cli.lens.readers.records import READERS
from apm_cli.lens.readers.sources import platform_name

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def world(tmp_path: Path) -> dict:
    project = tmp_path / "proj"
    home = tmp_path / "home"
    system = tmp_path / "ProgramData"
    (project / ".git").mkdir(parents=True)
    _write(
        project / ".agents" / "skills" / "shared" / "SKILL.md",
        "---\ndescription: shared skill\n---\n",
    )
    _write(project / ".claude" / "skills" / "only-claude" / "SKILL.md")
    _write(project / ".mcp.json", json.dumps({"mcpServers": {"github": {"command": "secret-cmd"}}}))
    _write(project / ".cursor" / "mcp.json", "{broken")
    _write(
        project / ".codex" / "config.toml",
        '[mcp_servers.docs]\nurl = "https://docs.example.com/mcp"\n',
    )
    _write(
        home / ".claude" / "plugins" / "installed_plugins.json",
        json.dumps({"version": 2, "plugins": {"review@market": []}}),
    )
    (home / ".gemini" / "extensions" / "ext-one").mkdir(parents=True)
    _write(home / ".agents" / "skills" / "personal" / "SKILL.md")
    _write(system / "opencode" / "skills" / "org-skill" / "SKILL.md")
    return {
        "cwd": str(project),
        "home": str(home),
        "scopes": ["project", "user", "system"],
        "env": {"ProgramData": str(system)},
        "platform": "win32",
    }


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        str(path): (path.read_bytes() if path.is_file() and not path.is_symlink() else None)
        for path in sorted(root.rglob("*"))
    }


def _by_name(result: NativeScan) -> dict[str, model.Item]:
    return {item.name: item for item in result.items}


def test_scan_lists_native_items_once_with_their_readers(world: dict, tmp_path: Path) -> None:
    before = _snapshot(tmp_path)
    result = scan(world)
    assert _snapshot(tmp_path) == before
    items = _by_name(result)
    shared = items["shared"]
    assert (shared.kind, shared.scope, shared.state, shared.source.layer, shared.source.where) == (
        "skill",
        "project",
        "found",
        "unrecorded",
        ".agents/skills",
    )
    assert shared.description == "shared skill"
    assert len(shared.locations) == 1
    readers = [ref.harness for ref in shared.locations[0].harnesses]
    assert "claude" not in readers and {"codex", "copilot", "cursor", "gemini", "hermes"} <= set(
        readers
    )
    assert [ref.harness for ref in items["only-claude"].locations[0].harnesses] == [
        "claude",
        "copilot",
        "cursor",
        "opencode",
    ]
    assert sum(1 for item in result.items if item.name == "shared") == 1


def test_scan_sources_carry_the_render_contract(world: dict) -> None:
    items = _by_name(scan(world))
    plugin = items["review"]
    assert (plugin.kind, plugin.source.layer, plugin.source.record_kind, plugin.source.owner) == (
        "plugin",
        "harness-plugin",
        "claude plugin",
        "you",
    )
    assert items["ext-one"].source.record_kind == "gemini extension"
    org = items["org-skill"]
    assert (org.scope, org.source.layer, org.source.owner) == ("system", "org-file", "org")
    assert org.source.where == os.path.normpath(
        os.path.join(world["env"]["ProgramData"], "opencode", "skills")
    )
    github = items["github"]
    location = github.locations[0]
    assert (github.kind, location.entry, location.evidence.configured) == (
        "mcp",
        "mcpServers.github",
        "declared",
    )
    assert github.mcp == {"transport": "stdio", "arg_count": 0, "env_keys": []}
    assert "secret-cmd" not in repr(scan(world))


def test_coverage_says_absent_unreadable_and_trust_unknown(world: dict) -> None:
    cells = {(cell.harness, cell.source): cell for cell in scan(world).coverage}
    assert cells[("cursor", ".cursor/mcp.json")].status == "unreadable"
    assert cells[("cursor", ".cursor/mcp.json")].reason == "invalid JSON"
    assert cells[("claude", ".mcp.json")].status == "read"
    assert cells[("claude", "CLAUDE.md")].status == "absent"
    assert cells[("codex", ".codex/config.toml")].status == "trust-unknown"
    assert cells[("openclaw", "skills")].status == "unsupported"
    for cell in cells.values():
        assert cell.status in model.COVERAGE_STATUSES
        assert cell.doc_url.startswith("https://")


def test_malformed_file_does_not_hide_other_items(world: dict) -> None:
    names = {item.name for item in scan(world).items}
    assert {"github", "docs", "shared"} <= names


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_not_visible_comes_from_records_for_the_running_os(world: dict, platform: str) -> None:
    result = scan({**world, "platform": platform})
    word = platform_name(platform)
    assert {os_word for row in result.not_visible for os_word in row.os} <= {
        "linux",
        "macos",
        "windows",
    }
    expected = {
        (record.target, channel.channel)
        for record in READERS.values()
        if record.is_harness
        for channel in record.unobservable
        if word in channel.os
    }
    assert {(row.harness, row.channel) for row in result.not_visible} == expected


def test_targets_narrow_the_scan_and_name_skipped_harnesses(world: dict) -> None:
    no_sources = sorted(
        name for name, record in READERS.items() if record.is_harness and not record.sources
    )
    result = scan({**world, "harnesses": ["codex", *no_sources]})
    assert result.skipped == tuple(no_sources)
    assert {cell.harness for cell in result.coverage} == {"codex"}
    assert set(result.order_rules) == {"codex"}
    assert result.order_rules["codex"]["skill"]["url"].startswith("https://")
    assert {
        ref.detected for item in result.items for loc in item.locations for ref in loc.harnesses
    } == {
        True,
        False,
    }


def test_scopes_limit_what_is_read(world: dict) -> None:
    result = scan({**world, "scopes": ["user", "system"], "cwd": None})
    assert {item.scope for item in result.items} == {"user", "system"}
    assert all(cell.scope != "project" for cell in result.coverage)


@pytest.mark.skipif(sys.platform == "win32", reason="FIFOs")
def test_hostile_skill_md_does_not_abort_the_scan(world: dict) -> None:
    hostile = Path(world["cwd"]) / ".agents" / "skills" / "fifo"
    hostile.mkdir()
    os.mkfifo(hostile / "SKILL.md")
    items = _by_name(scan(world))
    assert items["fifo"].description is None
    assert "shared" in items


def _count_fs_calls(monkeypatch, ctx: dict) -> int:
    calls = {"n": 0}
    for name in ("lstat", "stat", "scandir", "open"):
        real = getattr(os, name)

        def counted(*args, _real=real, **kwargs):
            calls["n"] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(os, name, counted)
    scan(ctx)
    monkeypatch.undo()
    return calls["n"]


def test_filesystem_calls_scale_linearly_with_skills(tmp_path: Path, monkeypatch) -> None:
    def world_with(count: int) -> dict:
        root = tmp_path / str(count)
        for index in range(count):
            _write(
                root / "proj" / ".agents" / "skills" / f"s{index}" / "SKILL.md",
                "---\nname: s\n---\n",
            )
        (root / "home").mkdir(parents=True)
        return {
            "cwd": str(root / "proj"),
            "home": str(root / "home"),
            "env": {},
            "platform": "linux",
        }

    small = _count_fs_calls(monkeypatch, world_with(20))
    large = _count_fs_calls(monkeypatch, world_with(200))
    assert large / small <= 10.5


def test_scan_opens_no_socket(world: dict, monkeypatch) -> None:
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError("apm list readers must stay offline")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert scan(world).items


def test_an_empty_selection_reads_nothing(world: dict) -> None:
    result = scan({**world, "harnesses": []})
    assert (result.items, result.coverage, result.not_visible) == ((), (), ())


def test_plugin_activation_entry_feeds_its_install_record(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".copilot" / "installed-plugins" / "market" / "tool").mkdir(parents=True)
    (home / ".copilot" / "installed-plugins" / "other" / "tool").mkdir(parents=True)
    _write(
        home / ".copilot" / "settings.json",
        json.dumps({"enabledPlugins": {"tool@market": False, "ghost@market": True}}),
    )
    ctx = {"cwd": None, "home": str(home), "scopes": ["user"], "env": {}, "platform": "linux"}
    plugins = sorted(
        (
            item.name,
            item.source.plugin_id,
            item.source.layer,
            item.locations[0].evidence.present,
            item.locations[0].evidence.configured,
            item.locations[0].evidence.evidence_source,
        )
        for item in scan({**ctx, "harnesses": ["copilot"]}).items
        if item.kind == "plugin"
    )
    assert plugins == [
        ("ghost", "ghost@market", "harness-plugin", "no", "enabled", "~/.copilot/settings.json"),
        ("tool", "tool@market", "harness-plugin", "yes", "disabled", "~/.copilot/settings.json"),
        ("tool", "tool@other", "harness-plugin", "yes", None, None),
    ]


def test_project_activation_entry_overrides_user_and_local_overrides_shared(tmp_path: Path) -> None:
    home = tmp_path / "home"
    project = tmp_path / "proj"
    _write(
        home / ".claude" / "plugins" / "installed_plugins.json",
        json.dumps({"version": 2, "plugins": {"p@m": []}}),
    )
    _write(home / ".claude" / "settings.json", json.dumps({"enabledPlugins": {"p@m": True}}))
    _write(project / ".claude" / "settings.json", json.dumps({"enabledPlugins": {"p@m": True}}))
    _write(
        project / ".claude" / "settings.local.json", json.dumps({"enabledPlugins": {"p@m": False}})
    )
    ctx = {
        "cwd": str(project),
        "home": str(home),
        "env": {},
        "platform": "linux",
        "harnesses": ["claude"],
    }
    (plugin,) = [item for item in scan(ctx).items if item.kind == "plugin"]
    evidence = plugin.locations[0].evidence
    # No plugin root exists anywhere: ``present`` speaks for the install record
    # only, and the content stays ``not-checked``. A root's bytes are judged
    # apart, in the text note of lens.plugin_roots (a removed root with its
    # record and setting kept is ``unverifiable`` there; tests/unit/lens/
    # test_plugin_roots.py).
    assert (
        plugin.name,
        evidence.present,
        evidence.content,
        evidence.configured,
        evidence.evidence_source,
    ) == ("p", "yes", "not-checked", "disabled", ".claude/settings.local.json")


def test_a_folded_plugin_declaration_keeps_its_owning_scope() -> None:
    """#6764: a project settings entry folded into a user install record of the same
    plugin id leaves its own scope on the record, so the project lock's claim matches."""
    from apm_cli.lens.readers import _join_plugin_declarations
    from apm_cli.lens.readers.sources import Observation

    install = Observation(
        "plugin", "kit", "user", "/home/me/.claude/plugins/installed_plugins.json",
        "plugins.kit@apm-p-1", "harness-plugin", "~/.claude/plugins/installed_plugins.json",
        record_kind="claude plugin", plugin_id="kit@apm-p-1",
    )  # fmt: skip
    declaration = Observation(
        "plugin", "kit", "project", "/work/proj/.claude/settings.json",
        "enabledPlugins.kit@apm-p-1", "harness-plugin", ".claude/settings.json",
        record_kind="claude plugin", plugin_id="kit@apm-p-1", configured="enabled",
        declaration=True,
    )  # fmt: skip

    (kept,) = _join_plugin_declarations([install, declaration])

    assert kept is install
    assert (kept.scope, kept.declared_scope, kept.configured) == ("user", "project", "enabled")
