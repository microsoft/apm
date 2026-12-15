"""yaml_to_str(quote_strings=True): string values stay strings for YAML 1.2 readers.

PyYAML resolves plain scalars by YAML 1.1 rules and writes ``1e3`` or ``0o17``
unquoted, since to it they are strings. js-yaml (YAML 1.2), which Gemini CLI
uses for agent frontmatter, reads them as numbers.
"""

import pytest
import yaml

from apm_cli.utils.yaml_io import yaml_to_str

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-frontmatter-bom-bounded-yaml")]


def test_quote_strings_quotes_values_and_keeps_keys_plain():
    data = {
        "name": "1e3",
        "description": "it's 0o17\nsecond line",
        "author": "L\u00f3pez",
        "tools": ["read_file", "1E3"],
        "max_turns": 10,
        "temperature": 0.5,
        "enabled": True,
        "nested": {"key": "-1e3"},
    }

    result = yaml_to_str(data, quote_strings=True)

    assert yaml.safe_load(result) == data
    assert result.startswith("name: '1e3'\n")
    assert "max_turns: 10\n" in result
    assert "temperature: 0.5\n" in result
    assert "enabled: true\n" in result
    assert "  key: '-1e3'\n" in result
    assert "- '1E3'\n" in result
    assert "L\u00f3pez" in result


def test_quote_strings_writes_repeated_objects_without_anchors():
    shared = ["read_file"]

    result = yaml_to_str({"tools": shared, "x-copy": shared}, quote_strings=True)

    assert "&" not in result
    assert result == "tools:\n- 'read_file'\nx-copy:\n- 'read_file'\n"


def test_quote_strings_is_off_by_default():
    assert yaml_to_str({"name": "1e3"}) == "name: 1e3\n"
