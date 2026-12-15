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
        }
    ),
    "https://kiro.dev/docs/hooks/ (schema, PostFileSave), /docs/hooks/types/ (trigger ids),"
    " /docs/hooks/actions/ (PreTaskExec)",
)
DOCUMENTED["antigravity"] = (
    frozenset(
        {"SessionStart", "PreToolUse", "PostToolUse", "PreInvocation", "PostInvocation", "Stop"}
    ),
    "https://antigravity.google/docs/hooks (Supported events; .agents/hooks.json)",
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


def test_a_no_hooks_harness_retires_the_hooks_an_older_apm_wrote(tmp_path) -> None:
    """#6694: the next install removes APM's Windsurf hook entries; the user's stay."""
    import dataclasses
    import json

    from apm_cli.install.manifest_reconcile import reconcile_dropped_merge_hook_targets
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import PrimitiveMapping
    from apm_cli.models.apm_package import APMPackage, PackageInfo

    windsurf = KNOWN_TARGETS["windsurf"]
    older = dataclasses.replace(
        windsurf,
        primitives={
            **windsurf.primitives,
            "hooks": PrimitiveMapping("", "hooks.json", "windsurf_hooks"),
        },
    )
    project = tmp_path / "proj"
    (project / ".windsurf").mkdir(parents=True)
    pkg = tmp_path / "apm_modules" / "pkg"
    (pkg / "hooks").mkdir(parents=True)
    hook = [{"hooks": [{"type": "command", "command": "echo apm"}]}]
    (pkg / "hooks" / "h.json").write_text(json.dumps({"hooks": {"PreToolUse": hook}}))
    info = PackageInfo(package=APMPackage(name="pkg", version="1.0.0"), install_path=pkg)
    HookIntegrator().integrate_hooks_for_target(older, info, project)
    config = project / ".windsurf" / "hooks.json"
    data = json.loads(config.read_text())
    mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
    data["hooks"]["PreToolUse"].append(mine)
    config.write_text(json.dumps(data))

    reconcile_dropped_merge_hook_targets(project, [windsurf], None)

    assert json.loads(config.read_text())["hooks"] == {"PreToolUse": [mine]}
    assert not (project / ".windsurf" / "apm-hooks.json").exists()
