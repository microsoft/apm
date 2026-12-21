"""Binding, provenance and isolation regressions adapted from #3199."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from apm_cli.hook_contract import _entries_to_ir
from apm_cli.integration.hook_native_formats import (
    _legacy_hook_entries,
    _render_nested_document,
    _to_antigravity_hook_entries,
    _to_claude_hook_entries,
    _to_codex_hook_entries,
    _to_gemini_hook_entries,
)

pytestmark = pytest.mark.unit

_ENV = {"APM_TEST": "value", "NESTED": {"LEVEL": ["a", {"b": 1}]}}
_ARGS = ["--flag", {"key": [1, 2]}]
_NESTED_RENDERERS = [
    _to_claude_hook_entries,
    _to_codex_hook_entries,
    _to_gemini_hook_entries,
    lambda entries: _to_antigravity_hook_entries(entries, "PreToolUse"),
]


def _nested_entries() -> list[dict[str, Any]]:
    """Build independent source metadata with binding provenance."""
    return [
        {
            "matcher": "Bash",
            "_apm_source": "pkg",
            "labels": {"team": ["core"]},
            "hooks": [
                {
                    "type": "command",
                    "command": "./scripts/check.sh",
                    "timeout": 5,
                    "env": copy.deepcopy(_ENV),
                    "args": copy.deepcopy(_ARGS),
                }
            ],
        }
    ]


@pytest.mark.parametrize(
    ("render", "timeout", "matcher"),
    list(
        zip(
            _NESTED_RENDERERS,
            [5, 5, 5000, 5],
            # Antigravity names the Bash tool run_command (#5551).
            ["Bash", "Bash", "Bash", "run_command"],
            strict=True,
        )
    ),
    ids=["claude", "codex", "gemini", "antigravity-nested"],
)
def test_nested_targets_preserve_binding_metadata_and_provenance(
    render: Callable[[list], list], timeout: int, matcher: str
) -> None:
    """Nested native groups keep metadata and existing binding provenance."""
    entries = _nested_entries()
    expected = copy.deepcopy(entries)
    expected[0]["hooks"][0]["timeout"] = timeout
    expected[0]["matcher"] = matcher

    assert json.loads(json.dumps(render(entries))) == expected


@pytest.mark.parametrize(
    ("matcher", "written"),
    [
        ("mcp__x|mcp__x", "mcp__x|mcp__x"),
        ("Edit|replace", "replace|replace"),
        ("Bash|Bash", "run_shell_command|run_shell_command"),
    ],
)
def test_gemini_matcher_keeps_every_alternative(matcher: str, written: str) -> None:
    """#7270: each alternative is translated in place; none is dropped, as on main."""
    command = {"type": "command", "command": "./scripts/check.sh"}
    rendered = _to_gemini_hook_entries([{"matcher": matcher, "hooks": [command]}], "BeforeTool")

    assert rendered[0]["matcher"] == written


def test_gemini_legacy_rendering_keeps_the_untranslated_matcher() -> None:
    """#7270: ownership matching still recognizes what 1.0.0 wrote (matcher 'Bash')."""
    command = {"type": "command", "command": "./scripts/check.sh"}
    entries = [{"matcher": "Bash", "hooks": [command]}]

    assert _legacy_hook_entries(entries, "gemini", "BeforeTool") == [
        {"matcher": "Bash", "hooks": [command]}
    ]
    assert _to_gemini_hook_entries(entries, "BeforeTool")[0]["matcher"] == "run_shell_command"


def test_antigravity_flat_preserves_metadata_and_provenance() -> None:
    """Flat Antigravity output retains arrays and ownership without a wrapper."""
    rendered = _to_antigravity_hook_entries(
        [{"_apm_source": "pkg", "bash": "echo test", "env": _ENV, "args": _ARGS, "timeout": 3}],
        "SessionStart",
    )

    assert json.loads(json.dumps(rendered)) == [
        {
            "env": _ENV,
            "args": _ARGS,
            "command": "echo test",
            "timeout": 3,
            "_apm_source": "pkg",
        }
    ]


@pytest.mark.parametrize(
    "render",
    [*_NESTED_RENDERERS, lambda entries: _to_antigravity_hook_entries(entries, "SessionStart")],
    ids=["claude", "codex", "gemini", "antigravity-nested", "antigravity-flat"],
)
def test_raw_entries_are_materialized_independently(render: Callable[[list], list]) -> None:
    """Each raw-entry adapter returns mutable JSON detached from source arrays."""
    raw = [{"env": {"APM_TEST": "value"}}, ["x", {"y": [1]}]]
    source = copy.deepcopy(raw)

    rendered = render([raw])

    assert json.loads(json.dumps(rendered)) == [source]
    rendered[0][0]["env"]["APM_TEST"] = "mutated"
    rendered[0][1][1]["y"].append(2)
    assert raw == source
    assert render([raw]) == [source]


def test_rendered_binding_handler_and_raw_output_are_independent_of_ir_and_source() -> None:
    """Mutation of binding, handler and raw containers cannot reach source or IR."""
    entries = [*_nested_entries(), [{"env": {"A": ["1"]}}]]
    source = copy.deepcopy(entries)
    document = _entries_to_ir(entries)

    first = _render_nested_document(document, timeout_milliseconds=False)
    first[0]["labels"]["team"].append("mutated")
    first[0]["hooks"][0]["env"]["NESTED"]["LEVEL"][1]["b"] = 2
    first[0]["hooks"][0]["args"].clear()
    first[1][0]["env"]["A"].append("mutated")

    assert entries == source
    assert (
        json.loads(json.dumps(_render_nested_document(document, timeout_milliseconds=False)))
        == source
    )


def test_antigravity_legacy_keys_match_v0392_untranslated_matchers() -> None:
    """Thread hook_native_formats.py:835: a run_.* entry v0.39.2 deployed keeps a key."""
    from apm_cli.integration.hook_native_formats import _legacy_hook_entries

    entry = {"matcher": "run_.*", "hooks": [{"type": "command", "command": "x"}]}

    assert _legacy_hook_entries([entry], "antigravity", "PreToolUse") == [entry]
    assert _legacy_hook_entries([entry], "antigravity", "SessionStart") == []


def test_copilot_payload_check_rejects_nested_groups_and_accepts_flat_entries() -> None:
    """#6061: Copilot CLI silently skips an entry that wraps its handlers in hooks."""
    from apm_cli.integration.hook_native_formats import validate_copilot_payload

    nested = {
        "version": 1,
        "hooks": {"sessionStart": [{"hooks": [{"type": "command", "command": "echo x"}]}]},
    }
    flat = {
        "version": 1,
        "hooks": {"sessionStart": [{"type": "command", "command": "echo x", "timeoutSec": 10}]},
    }

    assert validate_copilot_payload(nested) == [
        "hook event 'sessionStart' entry 0 must be a flat handler, not a hooks group"
    ]
    assert validate_copilot_payload(flat) == []
