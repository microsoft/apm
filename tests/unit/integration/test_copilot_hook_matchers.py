"""Copilot hook groups keep their tool guard (#6530).

A package hook group whose matcher is a plain Claude tool name, or a ``|``
list of them, renders for Copilot as flat entries carrying the translated
Copilot ``matcher``, per Copilot's documented Claude-name table
(https://docs.github.com/en/copilot/reference/hooks-reference, "Claude-format
matchers"). Any other matcher is skipped for Copilot and named once, never
widened to every tool or half translated.
"""

from __future__ import annotations

import copy

import pytest

from apm_cli.integration.hook_native_formats import (
    COPILOT_TOOLS_FOR_CLAUDE,
    to_copilot_hook_entries,
    warn_skipped_copilot_groups,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-hooks.translatable_guard_kept")]


def test_the_mapping_is_copilots_documented_table() -> None:
    """Pinned to the hooks reference's "Claude-format matchers" table; never wider."""
    assert COPILOT_TOOLS_FOR_CLAUDE == {
        "Bash": ("bash", "powershell"),
        "Read": ("view",),
        "Write": ("create",),
        "Edit": ("edit", "str_replace_editor", "apply_patch"),
        "Grep": ("grep", "rg"),
        "Glob": ("glob",),
        "WebFetch": ("web_fetch",),
        "WebSearch": ("web_search",),
        "AskUserQuestion": ("ask_user",),
        "TodoWrite": ("update_todo",),
        "Agent": ("task",),
        "Task": ("task",),
    }


def _group(matcher: str | None, command: str = "./guard.sh") -> dict:
    group: dict = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


@pytest.mark.parametrize(
    ("event", "matcher", "rendered"),
    [
        ("PreToolUse", "Bash", "bash|powershell"),
        ("preToolUse", "Bash|Edit", "bash|powershell|edit|str_replace_editor|apply_patch"),
        ("PostToolUse", "Read|Write", "view|create"),
        ("permissionRequest", "Grep|Glob", "grep|rg|glob"),
        ("PreToolUse", "Task|Agent", "task"),
        ("PreToolUse", "WebFetch|WebSearch|AskUserQuestion|TodoWrite", None),
    ],
)
def test_a_plain_tool_guard_keeps_its_translated_matcher(
    event: str, matcher: str, rendered: str | None
) -> None:
    skipped: list = []

    flat = to_copilot_hook_entries([_group(matcher)], event, skipped)

    expected = rendered or "web_fetch|web_search|ask_user|update_todo"
    assert flat == [
        {"type": "command", "command": "./guard.sh", "timeoutSec": 5, "matcher": expected}
    ]
    assert skipped == []


@pytest.mark.parametrize(
    ("matcher", "named"),
    [
        ("Bash|Weird", "Weird"),
        ("mcp__.*", None),
        ("mcp__github__create_issue", "mcp__github__create_issue"),
        ("Notebook.*", None),
        ("bash", "bash"),
        ("Bash | Edit", None),
    ],
)
def test_any_other_matcher_is_skipped_and_named_once(
    matcher: str, named: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    skipped: list = []

    flat = to_copilot_hook_entries([_group(matcher), _group(matcher)], "PreToolUse", skipped)
    warn_skipped_copilot_groups("guard-kit", "guards.json", skipped)

    assert flat == []
    out = " ".join(capsys.readouterr().out.split())
    assert out.count("Hook group skipped for Copilot only") == 1, out
    assert f"matcher '{matcher}' (2 groups)" in out, out
    assert "package 'guard-kit' (guards.json)" in out, out
    if named is not None:
        assert f"unknown tool name '{named}'" in out, out


def test_tool_guards_on_other_events_stay_skipped() -> None:
    skipped: list = []

    assert to_copilot_hook_entries([_group("Bash")], "SessionStart", skipped) == []
    assert skipped == [("SessionStart", "Bash", 1)]


def test_match_all_groups_and_flat_entries_render_as_before() -> None:
    flat_entry = {"type": "command", "command": "echo flat", "matcher": "Bash"}
    entries = [_group(None, "echo none"), _group("*", "echo star"), _group(".*", "echo dot")]
    entries.append(flat_entry)
    before = copy.deepcopy(entries)

    flat = to_copilot_hook_entries(entries, "PreToolUse", [])

    assert flat == [
        {"type": "command", "command": "echo none", "timeoutSec": 5},
        {"type": "command", "command": "echo star", "timeoutSec": 5},
        {"type": "command", "command": "echo dot", "timeoutSec": 5},
        flat_entry,
    ]
    assert entries == before
