"""The owner that reads a user-owned config or refuses it by name (#5596)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.user_config_reader import (
    UTF8_BOM,
    UnparseableUserConfigError,
    decode_user_config,
    parse_user_json,
    parse_user_toml,
    render_user_json,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_PATH = Path("/p/.claude/settings.json")


@pytest.mark.parametrize(
    ("text", "position"),
    [
        ('{\n  "model": "opus",\n}\n', "line 3 column 1"),
        ('{\n  "model": "op', "line 2 column 12"),
        ("", "line 1 column 1"),
        (UTF8_BOM + UTF8_BOM + "{}", "line 1 column 1"),
    ],
    ids=["trailing-comma", "truncated", "empty", "double-bom"],
)
def test_parse_error_names_the_file_and_position(text: str, position: str) -> None:
    with pytest.raises(UnparseableUserConfigError) as caught:
        parse_user_json(text, _PATH, shown=".claude/settings.json")

    message = str(caught.value)
    assert message.startswith("Refusing to change .claude/settings.json: it is not valid JSON")
    assert position in message and "left the file unchanged" in message
    assert message.isascii()


def test_bom_is_accepted_and_written_back() -> None:
    document = parse_user_json(UTF8_BOM + '{"model": "opus"}', _PATH)
    document["hooks"] = {}

    rendered = render_user_json(document)

    assert rendered == UTF8_BOM + '{\n  "model": "opus",\n  "hooks": {}\n}\n'
    assert render_user_json(parse_user_json('{"a": 1}', _PATH)) == '{\n  "a": 1\n}\n'


def test_non_utf8_bytes_are_refused_by_name() -> None:
    with pytest.raises(UnparseableUserConfigError, match=r"byte 1: not UTF-8 text"):
        decode_user_config(b"{\xff}", _PATH, kind="JSON")


def test_toml_error_names_the_file_and_position() -> None:
    with pytest.raises(UnparseableUserConfigError) as caught:
        parse_user_toml('model = "x"\n[mcp_servers.a\n', Path("c.toml"), shown=".codex/config.toml")

    message = str(caught.value)
    assert "Refusing to change .codex/config.toml: it is not valid TOML (line 2" in message
    assert " at line " not in message


def test_read_only_mcp_view_names_an_unparseable_config_once(tmp_path: Path) -> None:
    """A read-only MCP view reads a broken config as empty, named once per run."""
    from unittest.mock import patch

    from apm_cli.adapters.client.cursor import CursorClientAdapter

    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text('{\n  "mcpServers": {},\n}\n', encoding="utf-8")
    adapter = CursorClientAdapter(project_root=tmp_path)

    with patch("apm_cli.core.null_logger._rich_warning") as warn:
        assert adapter.get_current_config() == {}
        assert adapter.get_current_config() == {}

    warn.assert_called_once()
    message = warn.call_args.args[0]
    assert message.startswith("Refusing to change .cursor/mcp.json: it is not valid JSON (line 3")
    assert config.read_text(encoding="utf-8") == '{\n  "mcpServers": {},\n}\n'


def test_a_non_object_root_is_refused_only_when_an_object_is_required() -> None:
    assert parse_user_json("[]", _PATH) == []
    with pytest.raises(UnparseableUserConfigError) as caught:
        parse_user_json("[]", _PATH, shown=".claude/settings.json", require_object=True)

    assert str(caught.value).startswith(
        "Refusing to change .claude/settings.json: it is not a JSON object (root: found an array)"
    )


def test_bom_user_mcp_config_feeds_collision_detection(tmp_path: Path, monkeypatch) -> None:
    """A BOM-prefixed Copilot user config still lists its servers for collision checks."""
    from apm_cli.adapters.client.copilot import CopilotClientAdapter
    from apm_cli.core.conflict_detector import MCPConflictDetector

    monkeypatch.delenv("COPILOT_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = tmp_path / ".copilot" / "mcp-config.json"
    config.parent.mkdir()
    config.write_text(UTF8_BOM + '{"mcpServers": {"apm-srv": {"command": "mine"}}}', "utf-8")
    adapter = CopilotClientAdapter(project_root=tmp_path, user_scope=True)
    assert Path(adapter.get_config_path()) == config

    existing = MCPConflictDetector(adapter).get_existing_server_configs()

    assert existing == {"apm-srv": {"command": "mine"}}


@pytest.mark.parametrize("scope", ["project", "user"])
def test_bom_claude_mcp_config_feeds_collision_detection(
    tmp_path: Path, monkeypatch, scope: str
) -> None:
    """A BOM .mcp.json or ~/.claude.json still lists the same-name user server; bytes kept."""
    from apm_cli.adapters.client.claude import ClaudeClientAdapter
    from apm_cli.core.conflict_detector import MCPConflictDetector

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    user_scope = scope == "user"
    config = tmp_path / (".claude.json" if user_scope else ".mcp.json")
    raw = (UTF8_BOM + '{"mcpServers": {"apm-srv": {"command": "mine"}}}').encode("utf-8")
    config.write_bytes(raw)
    adapter = ClaudeClientAdapter(project_root=tmp_path, user_scope=user_scope)
    assert Path(adapter.get_config_path()).resolve() == config.resolve()

    existing = MCPConflictDetector(adapter).get_existing_server_configs()

    assert existing == {"apm-srv": {"command": "mine"}}
    assert config.read_bytes() == raw


def test_strict_audit_projection_reads_a_bom_config() -> None:
    """The audit's APM-owned projection accepts a BOM config and still refuses duplicates."""
    from apm_cli.integration.hook_ownership import project_apm_owned_hook_entries

    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo h"}]}
    config = json.dumps({"model": "opus", "hooks": {"PreToolUse": [entry]}})
    sidecar = json.dumps({"PreToolUse": [{**entry, "_apm_source": "pkg"}]}).encode()

    plain = project_apm_owned_hook_entries(config.encode(), sidecar, "hooks")
    bom = project_apm_owned_hook_entries((UTF8_BOM + config).encode(), sidecar, "hooks")

    assert bom == plain and b"echo h" in bom
    with pytest.raises(ValueError):
        project_apm_owned_hook_entries(b'{"hooks": {}, "hooks": {}}', sidecar, "hooks")


def test_strict_ownership_verification_reads_a_bom_config(tmp_path: Path) -> None:
    """_strict_object parses a BOM user config instead of raising (#5596)."""
    from apm_cli.integration.hook_ownership import _strict_object

    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir()
    config.write_text(UTF8_BOM + '{"hooks": {}}', encoding="utf-8")

    assert _strict_object(tmp_path, config) == {"hooks": {}}


@pytest.mark.parametrize(
    "raw", [b"", b"  \n", UTF8_BOM.encode("utf-8")], ids=["empty", "ws", "bom"]
)
def test_read_only_view_reads_a_blank_file_as_empty_without_a_refusal(
    tmp_path: Path, raw: bytes
) -> None:
    """The view and the MCP merge parser share one blank-file policy: {} and no [!]."""
    from unittest.mock import patch

    from apm_cli.adapters.client.cursor import CursorClientAdapter

    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_bytes(raw)
    adapter = CursorClientAdapter(project_root=tmp_path)

    with patch("apm_cli.core.null_logger._rich_warning") as warn:
        assert adapter.get_current_config() == {}

    warn.assert_not_called()
    assert config.read_bytes() == raw


def test_a_refusal_never_hides_another_cleanup_failure() -> None:
    """The refused config is named once; an unrelated failed config keeps its warning."""
    from apm_cli.install.target_filter import warn_target_reconcile_failure
    from apm_cli.utils.diagnostics import DiagnosticCollector

    refused = [".claude/settings.json", ".claude/apm-hooks.json"]
    stats = {
        "errors": 2,
        "failed_targets": ["claude", "cursor"],
        "failed_paths": [*refused, ".cursor/hooks.json", ".cursor/apm-hooks.json"],
        "refused_paths": refused,
        "refusals": ["Refusing to change .claude/settings.json: it is not valid JSON (x)."],
    }
    diagnostics = DiagnosticCollector()

    warn_target_reconcile_failure(diagnostics, "pkg", stats)

    from apm_cli.utils.diagnostics import CATEGORY_WARNING

    warnings = diagnostics.by_category().get(CATEGORY_WARNING, [])
    messages = [(d.message, d.detail) for d in warnings]
    assert messages[0][0].startswith("Refusing to change .claude/settings.json")
    assert len(messages) == 2
    assert ".cursor/hooks.json" in messages[1][1] and ".claude/settings.json" not in messages[1][1]


@pytest.mark.parametrize("raw", [UTF8_BOM, UTF8_BOM + "  \n", UTF8_BOM + '{"mcpServers": {}}'])
def test_write_receipt_check_reads_bom_files_like_the_adapters(tmp_path: Path, raw: str) -> None:
    """A BOM-only or BOM-prefixed MCP config parses for receipt checks, as adapters read it."""
    from apm_cli.install.mcp.write_receipts import _parses

    config = tmp_path / "mcp.json"
    config.write_text(raw, encoding="utf-8")

    assert _parses(str(config)) is True
    config.write_text(UTF8_BOM + "{,}", encoding="utf-8")
    assert _parses(str(config)) is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"mcpServers": {"s": {"command": "x"}}}', None),
        ("", None),
        ('{"mcpServers": [["s", {"command": "x"}]]}', "its 'mcpServers' table is not an object."),
        ('{"mcpServers": {"s": 1},}', "<json.loads position>"),
    ],
    ids=["object", "blank", "list-table", "trailing-comma"],
)
def test_mcp_cleanup_refusal_judges_the_config_before_any_change(
    tmp_path: Path, text: str, expected: str | None
) -> None:
    """#5593/#5653: the uninstall preflight's one MCP config decision."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.user_config_reader import mcp_cleanup_refusal

    client = ClientFactory.create_client("copilot", project_root=tmp_path, user_scope=False)
    config = tmp_path / "mcp.json"
    config.write_text(text, encoding="utf-8")

    refusal = mcp_cleanup_refusal(client, config, "mcp.json")
    if expected == "<json.loads position>":
        # The parser's own position, so a Python release that reports another column holds.
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            expected = f"is not valid JSON (line {exc.lineno} column {exc.colno}"

    assert (refusal is None) if expected is None else (expected in refusal)
    assert config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mcp_servers:\n  s:\n    command: x\n", None),
        ("", None),
        ("mcp_servers: []\n", "its 'mcp_servers' table is not an object."),
        ("- a\n- b\n", "it is not a YAML mapping (root"),
        ("mcp_servers: {s: [\n", "it is not valid YAML (line "),
    ],
    ids=["object", "blank", "list-table", "list-root", "malformed"],
)
def test_mcp_cleanup_refusal_judges_a_hermes_config_strictly(
    tmp_path: Path, text: str, expected: str | None
) -> None:
    """#5653 review: Hermes' YAML view never reads a broken or list table as empty."""
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.user_config_reader import mcp_cleanup_refusal

    client = ClientFactory.create_client("hermes", project_root=tmp_path, user_scope=True)
    config = tmp_path / "config.yaml"
    config.write_text(text, encoding="utf-8")

    refusal = mcp_cleanup_refusal(client, config, "config.yaml")

    assert (refusal is None) if expected is None else (expected in refusal), refusal
    assert config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("bound", [True, False], ids=["command-logger", "null-logger"])
def test_a_narrow_terminal_keeps_the_unparseable_configs_path_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bound: bool
) -> None:
    """#7519: the path to fix or remove copies as one piece."""
    from apm_cli.core.command_logger import CommandLogger, library_output
    from apm_cli.integration.user_config_reader import parse_mcp_json_or_warn

    config = tmp_path / "mcp.json"
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.setenv("COLUMNS", "40")

    with library_output(CommandLogger("install") if bound else None):
        parse_mcp_json_or_warn("{", config, None)

    out = capsys.readouterr().out
    assert f"Fix or remove {config}, then" in out, out
