"""Shared synthetic inventories for the ``apm list`` renderer and command tests."""

from __future__ import annotations

from apm_cli.lens import render
from apm_cli.lens.model import (
    CoverageCell,
    Evidence,
    HarnessRef,
    Inventory,
    Item,
    Location,
    NotVisible,
    Source,
)

H = "/w/home"
P = "/w/home/src/billing-api"
OK = Evidence(declared="yes", content="matches", content_check="hash")
FOUND = Evidence()
BANNED = (
    "loaded",
    "active",
    "allowed",
    "blocked",
    "enforced",
    "effective",
    "safe",
    "verified",
    "healthy",
    "trusted",
    "wins",
)


def _refs(*names: str, detected: bool = True) -> tuple[HarnessRef, ...]:
    return tuple(HarnessRef(name, detected) for name in names)


def _loc(path, harnesses, evidence=OK, *, entry=None, targets=()):
    return Location(path=path, entry=entry, harnesses=harnesses, targets=targets, evidence=evidence)


def _apm(package, layer="apm-project", locked=None):
    return Source(layer, "team", "knows", package=package, locked=locked, declared_in="apm.yml")


def _unrecorded(where):
    return Source("unrecorded", "none", "reads", where=where)


def _s1_items() -> tuple[Item, ...]:
    kit = _apm("acme-eng/review-kit", locked={"version": "2.1.0", "commit": "9f8e7d6c1b2a"})
    return (
        Item(
            "skill",
            "brainstorming",
            "user",
            _apm("obra/superpowers", "apm-user"),
            "ok",
            (
                _loc(f"{H}/.claude/skills/brainstorming", _refs("claude")),
                _loc(f"{H}/.copilot/skills/brainstorming", _refs("copilot")),
            ),
        ),
        Item(
            "skill",
            "pr-review",
            "project",
            kit,
            "ok",
            (
                _loc(f"{P}/.github/skills/pr-review", _refs("copilot")),
                _loc(f"{P}/.claude/skills/pr-review", _refs("claude", "copilot")),
                _loc(f"{P}/.agents/skills/pr-review", _refs("codex", "copilot")),
            ),
        ),
        Item(
            "skill",
            "pr-review",
            "user",
            _unrecorded("~/.claude/skills"),
            "found",
            (_loc(f"{H}/.claude/skills/pr-review", _refs("claude"), FOUND),),
        ),
        Item(
            "skill",
            "refactor-plan",
            "project",
            Source("self-reported", "none", "self-reported", package="github/awesome-copilot"),
            "found",
            (_loc(f"{P}/.agents/skills/refactor-plan", _refs("codex", "copilot"), FOUND),),
        ),
        Item(
            "skill",
            "review-checklist",
            "project",
            Source("apm-profile", "you", "knows", profile="personal:review"),
            "ok",
            (_loc(f"{P}/.agents/skills/review-checklist", _refs("claude", "codex", "copilot")),),
        ),
        Item(
            "agent",
            "reviewer",
            "project",
            kit,
            "ok",
            (_loc(f"{P}/.github/agents/reviewer.agent.md", _refs("copilot")),),
        ),
        Item(
            "mcp",
            "datadog",
            "project",
            _unrecorded(".mcp.json"),
            "found",
            (
                _loc(
                    f"{P}/.mcp.json", _refs("claude", "copilot"), FOUND, entry="mcpServers.datadog"
                ),
            ),
            mcp={"transport": "stdio", "arg_count": 1, "env_keys": ["DD_KEY"], "command": "CANARY"},
        ),
        Item(
            "mcp",
            "github",
            "project",
            Source("apm-project", "team", "knows", declared_in="apm.yml"),
            "ok",
            (_loc(f"{P}/.mcp.json", _refs("claude", "copilot"), entry="mcpServers.github"),),
        ),
        Item(
            "plugin",
            "code-review",
            "project",
            Source("harness-plugin", "none", "reads", record_kind="claude plugin"),
            "found",
            (_loc(f"{P}/.claude/plugins/code-review", _refs("claude"), FOUND),),
        ),
    )


def _context(**overrides) -> dict:
    ctx = {
        "roots": {"project": P, "user": H},
        "scopes": ["project", "user", "system"],
        "scopes_not_read": [],
        "harnesses": ["claude", "codex", "copilot"],
        "skipped": [],
        "target": None,
        "profiles_applied": ["personal:review"],
        "has_manifest": True,
        "order_rules": {"claude": {"skill": {"url": "https://example.test/claude", "text": "r"}}},
    }
    ctx.update(overrides)
    return ctx


def _s1(**overrides) -> Inventory:
    return Inventory(
        context=_context(**overrides),
        items=_s1_items(),
        coverage=(
            CoverageCell("claude", "system", "/etc/claude-code/managed-settings.json", "read"),
        ),
        not_visible=(
            NotVisible("claude", "server-managed settings", (), "https://example.test/a"),
            NotVisible("copilot", "MDM settings", ("macos", "windows"), "https://example.test/b"),
        ),
    )


def _opts(**kwargs) -> render.RenderOptions:
    return render.RenderOptions(home=H, os_name="linux", **kwargs)
