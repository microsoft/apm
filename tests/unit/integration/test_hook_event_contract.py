"""Every hook event APM writes is one its harness documents, mapped as upstream maps it (#6644).

Table-driven over every hook target in ``KNOWN_TARGETS``. Each pinned list and
mapping row cites its source; a harness without a verified list is named in
``UNPINNED`` with its reason, so a new hook target can never pass unchecked.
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

# Hook targets with no verified, source-cited event list yet (reported to QL, #6644).
UNPINNED: dict[str, str] = {
    "codex": "developers.openai.com/codex/hooks names events in prose only; no list pinned yet",
    "windsurf": "docs.windsurf.com hooks page did not yield a verifiable event list",
    "kiro": "kiro.dev/docs/hooks lists triggers across pages; not pinned yet",
    "antigravity": "antigravity.google/docs/hooks: only nested Pre/PostToolUse verified",
}

# Mapped events a harness does not document today, held exactly (reported to QL, #6644):
# a fix removes the entry here, a new violation fails.
KNOWN_UNDOCUMENTED: frozenset[tuple[str, str]] = frozenset(
    {("copilot", "preTaskExecution"), ("copilot", "postTaskExecution")}
)


def _hook_targets() -> set[str]:
    return {name for name, target in KNOWN_TARGETS.items() if "hooks" in target.primitives}


def test_every_hook_target_is_pinned_or_named_unpinned() -> None:
    assert _hook_targets() == set(DOCUMENTED) | set(UNPINNED)
    assert not set(DOCUMENTED) & set(UNPINNED)


@pytest.mark.parametrize("harness", sorted(DOCUMENTED))
def test_every_mapped_event_is_one_the_harness_documents(harness: str) -> None:
    documented, source = DOCUMENTED[harness]
    written = set(_HOOK_EVENT_MAP.get(harness, {}).values())
    undocumented = {(harness, event) for event in written - documented}
    known = {row for row in KNOWN_UNDOCUMENTED if row[0] == harness}
    assert undocumented == known, f"not in {source}: {sorted(undocumented - known)}"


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
