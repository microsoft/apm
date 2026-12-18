"""Every hook event APM writes is one its harness documents, mapped as upstream maps it (#6644).

Table-driven over every hook target in ``KNOWN_TARGETS``. Each pinned list and
mapping row cites its source. A harness whose hook events or hook file cannot be
verified gets no hooks at all (``NO_HOOKS``), so a new hook target can never
pass unchecked (1.0 hook-event contract).
Event names alone are not enough: a name can exist and still fire at another
lifecycle point (Claude's per-turn ``Stop`` written as Gemini's once-per-session
``SessionEnd``), so each harness with an upstream mapping is checked row by row.
"""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP
from apm_cli.integration.hook_native_formats import (
    CLAUDE_HOOK_EVENTS,
    CLAUDE_HOOKS_DOC,
    CURSOR_NATIVE_EVENTS,
    GEMINI_HOOK_EVENTS,
    representable_hooks,
    retired_hook_target,
)
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-hooks.written_event_is_documented"),
]

_GEMINI = "https://github.com/google-gemini/gemini-cli/blob/main"

# harness -> (documented events, source)
DOCUMENTED: dict[str, tuple[frozenset[str], str]] = {
    "claude": (CLAUDE_HOOK_EVENTS, CLAUDE_HOOKS_DOC),
    "cursor": (CURSOR_NATIVE_EVENTS, "https://cursor.com/docs/hooks"),
    "gemini": (GEMINI_HOOK_EVENTS, f"{_GEMINI}/docs/hooks/index.md (event table)"),
    "copilot": (
        frozenset(
            {
                "sessionStart",
                "sessionEnd",
                "userPromptSubmitted",
                "preToolUse",
                "postToolUse",
                "postToolUseFailure",
                "permissionRequest",
                "errorOccurred",
                "agentStop",
                "subagentStart",
                "subagentStop",
                "preCompact",
                "notification",
            }
        ),
        "https://docs.github.com/en/copilot/reference/hooks-reference (hook types table)",
    ),
}
# Copilot also documents a VS Code compatible PascalCase name per event ("x / X" pairs).
DOCUMENTED["copilot"] = (
    DOCUMENTED["copilot"][0]
    | {
        "Stop",
        "ErrorOccurred",
        "PostToolUse",
        "PostToolUseFailure",
        "PreCompact",
        "PreToolUse",
        "SessionEnd",
        "SessionStart",
        "SubagentStop",
        "UserPromptSubmit",
        "PermissionRequest",  # "Claude-format matchers (PascalCase PermissionRequest)"
    },
    DOCUMENTED["copilot"][1] + " and its VS Code compatible PascalCase pairs",
)
DOCUMENTED["codex"] = (
    frozenset(
        {
            "SessionStart",
            "SessionEnd",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "PermissionRequest",
            "PreCompact",
            "PostCompact",
            "PreModelRequest",
            "PostModelRequest",
            "SubagentStart",
            "SubagentStop",
            "Stop",
        }
    ),
    "https://developers.openai.com/codex/hooks (events; project file .codex/hooks.json)",
)
DOCUMENTED["kiro"] = (
    frozenset(
        {
            "UserPromptSubmit",
            "Stop",
            "SubagentStop",
            "SessionStart",
            "SessionEnd",
            "AgentSpawn",
            "PreCompact",
            "PostCompact",
            "PreToolUse",
            "PostToolUse",
            "PermissionRequest",
            "PostFileSave",
            "PreTaskExec",
            "PostTaskExec",
            "PostFileCreate",
            "PostFileDelete",
        }
    ),
    "https://kiro.dev/docs/hooks/ (schema, PostFileSave), /docs/hooks/types/ (trigger ids),"
    " /docs/hooks/actions/ (PreTaskExec), /docs/ide/whats-new-v1/hooks/ (v1 triggers)",
)
DOCUMENTED["antigravity"] = (
    frozenset(
        {"SessionStart", "PreToolUse", "PostToolUse", "PreInvocation", "PostInvocation", "Stop"}
    ),
    "https://antigravity.google/docs/hooks (Supported events; .agents/hooks.json)",
)
DOCUMENTED["devin"] = (
    frozenset(
        {
            "PreToolUse",
            "PostToolUse",
            "PermissionRequest",
            "UserPromptSubmit",
            "Stop",
            "PreCompact",
            "PostCompaction",
            "SessionStart",
            "SessionTitle",
            "SessionEnd",
        }
    ),
    "https://docs.devin.ai/cli/extensibility/hooks/overview (Hook Events; .devin/config.json)",
)

# harness -> (source, {source event: harness event}), copied row by row from upstream.
UPSTREAM_MAPPINGS: dict[str, tuple[str, dict[str, str]]] = {
    "gemini": (
        f"{_GEMINI}/packages/cli/src/commands/hooks/migrate.ts (EVENT_MAPPING)",
        {
            "PreToolUse": "BeforeTool",
            "PostToolUse": "AfterTool",
            "UserPromptSubmit": "BeforeAgent",
            "Stop": "AfterAgent",
            "SubagentStop": "AfterAgent",
            "SubAgentStop": "AfterAgent",
            "SessionStart": "SessionStart",
            "SessionEnd": "SessionEnd",
            "PreCompact": "PreCompress",
            "Notification": "Notification",
        },
    ),
    "cursor": (
        "https://cursor.com/docs/reference/third-party-hooks (Claude Code hook mapping)",
        {
            "PreToolUse": "preToolUse",
            "PostToolUse": "postToolUse",
            "UserPromptSubmit": "beforeSubmitPrompt",
            "Stop": "stop",
            "SubagentStop": "subagentStop",
            "SessionStart": "sessionStart",
            "SessionEnd": "sessionEnd",
            "PreCompact": "preCompact",
        },
    ),
}

# Upstream rows APM deliberately does not follow; APM writes nothing for them.
DEVIATIONS: dict[tuple[str, str], str] = {
    ("gemini", "SubagentStop"): "Gemini has no subagents; a subagent's stop is not the "
    "main agent's AfterAgent, so APM skips it with a warning (reported to QL, #6644)",
    ("gemini", "SubAgentStop"): "same as SubagentStop (reported to QL, #6644)",
}

# Harnesses APM writes no hooks for, each with the verified reason. Windsurf is now
# Devin Local, which reads project hooks only from .devin/hooks.v1.json (or
# .devin/config*.json, .claude/settings*.json); nothing documents the
# .windsurf/hooks.json APM wrote, so every Windsurf hook there was dead.
NO_HOOKS: dict[str, str] = {
    "windsurf": "https://docs.devin.ai/cli/extensibility/hooks/overview.md (Where Hooks Live),"
    " linked from https://docs.windsurf.com/windsurf/cascade/hooks.md",
}


def _hook_targets() -> set[str]:
    return {name for name, target in KNOWN_TARGETS.items() if "hooks" in target.primitives}


def test_every_hook_target_has_a_pinned_cited_event_list() -> None:
    assert _hook_targets() == set(DOCUMENTED)
    assert not _hook_targets() & set(NO_HOOKS)


@pytest.mark.parametrize("harness", sorted(DOCUMENTED))
def test_every_mapped_event_is_one_the_harness_documents(harness: str) -> None:
    documented, source = DOCUMENTED[harness]
    undocumented = set(_HOOK_EVENT_MAP.get(harness, {}).values()) - documented
    assert not undocumented, f"not in {source}: {sorted(undocumented)}"


@pytest.mark.parametrize("harness", sorted(set(DOCUMENTED) - {"claude", "cursor"}))
def test_an_undocumented_event_is_never_written(harness: str) -> None:
    """Every spelling APM knows, plus a stray name: only documented events survive.

    Claude (refuses at install, #5584) and Cursor (refuses in its renderer) keep
    their own fail-closed paths; every other harness skips with one warning.
    """
    documented, source = DOCUMENTED[harness]
    event_map = _HOOK_EVENT_MAP.get(harness, {})
    spellings = {event for table in _HOOK_EVENT_MAP.values() for event in table} | {"Bogus"}
    hook = [{"hooks": [{"type": "command", "command": "x"}]}]
    document = {"hooks": dict.fromkeys(sorted(spellings), hook)}
    kept, _ = representable_hooks(document, harness, event_map)
    written = {event_map.get(event, event) for event in kept}
    assert written <= documented, f"not in {source}: {sorted(written - documented)}"


# Documented events a review showed an earlier head dropped (#6698 review), each with
# its source: they must be written, under the documented name.
DOCUMENTED_POSITIVES = [
    # docs.github.com/en/copilot/reference/hooks-reference: "Claude-format matchers
    # (PascalCase PermissionRequest)".
    ("copilot", "PermissionRequest", "PermissionRequest"),
    # kiro.dev/docs/ide/whats-new-v1/hooks/ ("Available triggers"; 0.x name migration).
    ("kiro", "PostFileCreate", "PostFileCreate"),
    ("kiro", "PostFileDelete", "PostFileDelete"),
    ("kiro", "PostTaskExec", "PostTaskExec"),
    ("kiro", "PostTaskExecution", "PostTaskExec"),
    ("kiro", "postTaskExecution", "PostTaskExec"),
]


@pytest.mark.parametrize(("harness", "event", "written"), DOCUMENTED_POSITIVES)
def test_a_documented_event_is_written_under_its_documented_name(
    harness: str, event: str, written: str
) -> None:
    documented, source = DOCUMENTED[harness]
    assert written in documented, f"{written} missing from {source}"
    event_map = _HOOK_EVENT_MAP.get(harness, {})
    document = {"hooks": {event: [{"hooks": [{"type": "command", "command": "x"}]}]}}
    kept, _ = representable_hooks(document, harness, event_map)
    assert {event_map.get(name, name) for name in kept} == {written}


@pytest.mark.parametrize("harness", sorted(UPSTREAM_MAPPINGS))
def test_the_mapping_follows_the_harness_upstream_mapping(harness: str) -> None:
    source, rows = UPSTREAM_MAPPINGS[harness]
    event_map = _HOOK_EVENT_MAP.get(harness, {})
    wrong = {}
    for event, want in rows.items():
        if (harness, event) in DEVIATIONS:
            document = {"hooks": {event: [{"hooks": [{"type": "command", "command": "x"}]}]}}
            kept, _ = representable_hooks(document, harness, event_map)
            if kept:
                wrong[event] = f"written as {event_map.get(event, event)}, expected skipped"
        elif event_map.get(event, event) != want:
            wrong[event] = f"{event_map.get(event, event)} != {want}"
    assert not wrong, f"rows differ from {source}: {wrong}"


def test_a_no_hooks_harness_retires_an_older_local_bundles_hooks_too(tmp_path) -> None:
    """#6698 review: a local bundle's Windsurf entries and their sidecar claim go on
    the next install as well; the user's entry stays."""
    import json

    from apm_cli.install.manifest_reconcile import reconcile_dropped_merge_hook_targets
    from apm_cli.integration.hook_ownership import local_bundle_hook_source_marker

    project = tmp_path / "proj"
    (project / ".windsurf").mkdir(parents=True)
    bundle = {"matcher": "", "hooks": [{"type": "command", "command": "echo bundle"}]}
    mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
    config = project / ".windsurf" / "hooks.json"
    config.write_text(json.dumps({"hooks": {"PreToolUse": [bundle, mine]}}))
    sidecar = project / ".windsurf" / "apm-hooks.json"
    marker = local_bundle_hook_source_marker("my-bundle")
    sidecar.write_text(json.dumps({"PreToolUse": [{**bundle, "_apm_source": marker}]}))

    reconcile_dropped_merge_hook_targets(project, [KNOWN_TARGETS["windsurf"]], None)

    assert json.loads(config.read_text())["hooks"] == {"PreToolUse": [mine]}
    assert not sidecar.exists()


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_no_hooks_harness_retires_the_hooks_an_older_apm_wrote(
    tmp_path, monkeypatch, scope
) -> None:
    """#6694: the next install removes APM's Windsurf hook entries; the user's stay.

    Retirement edits the file as a merged config (retirement_hook_config) even though
    is_merged_hook_config no longer names it for the edit hint: only APM's claimed
    entry goes, the user's entry is kept as it was, never the whole file (QL)."""
    import json

    from apm_cli.install.local_edits import is_merged_hook_config
    from apm_cli.install.manifest_reconcile import reconcile_dropped_merge_hook_targets

    user = scope == "user"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / ("home" if user else "proj")
    target = KNOWN_TARGETS["windsurf"].for_scope(user_scope=user)
    # What an older APM left: its entry plus the sidecar claim, beside the user's own entry.
    config = root / target.root_dir / "hooks.json"
    config.parent.mkdir(parents=True)
    apm = {"matcher": "", "hooks": [{"type": "command", "command": "echo apm"}]}
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
    config.write_text(json.dumps({"hooks": {"PreToolUse": [apm, mine]}}))
    sidecar = config.parent / "apm-hooks.json"
    sidecar.write_text(json.dumps({"PreToolUse": [{**apm, "_apm_source": "pkg"}]}))

    reconcile_dropped_merge_hook_targets(root, [target], None, user_scope=user)

    assert config.exists(), "the user's file is edited, never removed"
    assert json.loads(config.read_text())["hooks"] == {"PreToolUse": [mine]}
    assert not sidecar.exists()
    assert not is_merged_hook_config(f"{target.root_dir}/hooks.json")


def test_only_retirement_reads_the_retired_hook_table() -> None:
    """#6694 (QL): a retired hook target is never a hook target; only the retirement
    owners read its table, so no deploy, merge or audit path can reach it."""
    from pathlib import Path

    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, _RETIRED_HOOK_TARGETS

    src = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
    readers = {
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if "_RETIRED_HOOK_TARGETS" in path.read_text(encoding="utf-8")
    }
    assert readers == {
        "integration/hook_integrator.py",  # the definition
        "integration/_hook_dropped_targets.py",  # retirement_hook_config
        "integration/hook_native_formats.py",  # retired_hook_target
    }
    assert not set(_RETIRED_HOOK_TARGETS) & set(_MERGE_HOOK_TARGETS)
    assert all(retired_hook_target(name) for name in _RETIRED_HOOK_TARGETS)


def test_the_skip_notice_uses_the_right_article(capsys) -> None:
    """QL: 'an Antigravity hook event'; the Gemini wording stays 'a Gemini CLI'."""
    from pathlib import Path

    hook = [{"hooks": [{"type": "command", "command": "x"}]}]
    for harness in ("antigravity", "gemini"):
        representable_hooks({"hooks": {"Bogus": hook}}, harness, {}, ("pkg", Path("h.json")))
    out = " ".join(capsys.readouterr().out.split())
    assert out.count("event 'Bogus' is not an Antigravity hook event") == 1, out
    assert out.count("event 'Bogus' is not a Gemini CLI hook event") == 1, out
    assert "a Antigravity" not in out, out
