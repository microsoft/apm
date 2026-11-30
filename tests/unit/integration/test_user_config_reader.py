"""The owner that reads a user-owned config or refuses it by name (#5596)."""

from __future__ import annotations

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
