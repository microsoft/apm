"""Byte-equality pins for target tables derived from the target registry.

These tables were hand-written per harness before they were derived from
``core/target_catalog.py`` and ``integration/targets.py`` data. The pins hold
the derived values to the previous literals, so the derivation preserves
behaviour; the only intended deltas are listed where they apply.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.bundle.lockfile_enrichment import _CROSS_TARGET_MAPS
from apm_cli.compilation.context_optimizer import PLACEMENT_HIDDEN_TOOL_TREES
from apm_cli.core import target_detection as td
from apm_cli.core.target_catalog import (
    AUTO_DETECT_ORDER,
    SIGNAL_SCAN_ORDER,
    TARGET_CAPABILITIES,
    TARGET_DISPLAY_ORDER,
)
from apm_cli.integration.targets import agent_plugin_host_names
from apm_cli.native_plugins import scopes

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-accepted-target-vocabulary")]

_SIGNAL_WHITELIST = [
    ("claude", "dir", ".claude"),
    ("claude", "file", "CLAUDE.md"),
    ("cursor", "dir", ".cursor"),
    ("cursor", "file", ".cursorrules"),
    ("copilot", "file", ".github/copilot-instructions.md"),
    ("copilot", "file", ".github/mcp.json"),
    ("copilot", "dir", ".github/instructions"),
    ("copilot", "dir", ".github/agents"),
    ("copilot", "dir", ".github/prompts"),
    ("copilot", "dir", ".github/hooks"),
    ("codex", "dir", ".codex"),
    ("gemini", "dir", ".gemini"),
    ("gemini", "file", "GEMINI.md"),
    ("grok-build", "dir", ".grok"),
    ("opencode", "dir", ".opencode"),
    ("windsurf", "dir", ".windsurf"),
    ("kiro", "dir", ".kiro"),
    ("pi", "dir", ".pi"),
    ("devin", "dir", ".devin"),
]

_CANONICAL_TARGETS_ORDERED = [
    "claude",
    "copilot",
    "cursor",
    "codex",
    "gemini",
    "grok-build",
    "opencode",
    "windsurf",
    "kiro",
    "pi",
    "devin",
]

_CANONICAL_DEPLOY_DIRS = {
    "claude": ".claude/",
    "copilot": ".github/",
    "cursor": ".cursor/",
    "codex": ".codex/",
    "gemini": ".gemini/",
    "grok-build": ".grok/",
    "opencode": ".opencode/",
    "windsurf": ".windsurf/",
    "kiro": ".kiro/",
    "pi": ".pi/",
    "devin": ".devin/",
}

_CANONICAL_SIGNAL = {
    "claude": "CLAUDE.md",
    "copilot": ".github/copilot-instructions.md",
    "cursor": ".cursor/",
    "codex": ".codex/",
    "gemini": "GEMINI.md",
    "grok-build": ".grok/",
    "opencode": ".opencode/",
    "windsurf": ".windsurf/",
    "kiro": ".kiro/",
    "pi": ".pi/",
    "devin": ".devin/",
}

# Intended delta: "all" now lists .grok/, the root of the in-all grok-build target.
# Pi (#2908) joins every table as registry data only.
_DESCRIPTIONS = {
    "agent-skills": ".agents/skills/ only (cross-client shared skills -- no agents, hooks, or "
    "commands)",
    "antigravity": "AGENTS.md + .agents/rules/ + .agents/skills/ + .agents/hooks.json + "
    ".agents/mcp_config.json (explicit --target only)",
    "claude": "AGENTS.md + CLAUDE.md + .claude/commands/ + .claude/agents/ + .claude/skills/",
    "codex": "AGENTS.md + .agents/skills/ + .codex/agents/ + .codex/hooks.json",
    "copilot": "AGENTS.md + .github/copilot-instructions.md + .github/prompts/ + .github/agents/",
    "copilot-app": "unknown target",
    "copilot-cowork": "unknown target",
    "cursor": ".cursor/agents/ + .agents/skills/ + .cursor/rules/",
    "devin": "AGENTS.md + .devin/rules/ + .devin/agents/ + .agents/skills/ + .devin/config.json (hooks) + .devin/mcp_config.json",
    # Intended delta (#4593): gemini lists .gemini/agents/, where it now deploys agents.
    "gemini": "GEMINI.md + .gemini/agents/ + .gemini/commands/ + .agents/skills/ + "
    ".gemini/settings.json (MCP/hooks)",
    "grok-bot": "agent-data/workflows/ (project) or ~/agent-data/workflows/ (--global) -- "
    "skills only, explicit --target only",
    "grok-build": "AGENTS.md + .grok/rules/ + .grok/agents/ + .grok/commands/ + .grok/skills/",
    "grok-cloud": "unknown target",
    "hermes": "AGENTS.md + .agents/skills/ (project) or $HERMES_HOME/skills/ + "
    "$HERMES_HOME/config.yaml MCP (explicit --target only)",
    "intellij": "unknown target",
    "kiro": "AGENTS.md + .kiro/steering/ + .kiro/skills/ + .kiro/hooks/ + .kiro/settings/mcp.json",
    "openclaw": ".agents/skills/ (project) or ~/.openclaw/skills/ (--global) -- experimental",
    "opencode": "AGENTS.md + .opencode/agents/ + .opencode/commands/ + .agents/skills/",
    "pi": "AGENTS.md + .pi/prompts/ + .agents/skills/",
    "windsurf": "AGENTS.md + .windsurf/rules/ + .agents/skills/ + .windsurf/workflows/",
    "vscode": "AGENTS.md + .github/copilot-instructions.md + .github/prompts/ + .github/agents/",
    "agents": "AGENTS.md + .github/copilot-instructions.md + .github/prompts/ + .github/agents/",
    "all": "AGENTS.md + CLAUDE.md + GEMINI.md + .github/copilot-instructions.md + .github/ + "
    ".claude/ + .cursor/ + .opencode/ + .codex/ + .gemini/ + .windsurf/ + .kiro/ + "
    ".grok/ + .pi/ + .devin/ + .agents/",
    "minimal": "AGENTS.md only (create .github/, .claude/, or .gemini/ for full integration)",
    "bogus": "unknown target",
}

_AGENTS_MD_TARGETS = [
    "all",
    "antigravity",
    "claude",
    "codex",
    "cursor",
    "devin",
    "gemini",
    "grok-build",
    "hermes",
    "kiro",
    "minimal",
    "opencode",
    "pi",
    "vscode",
    "windsurf",
]

_DETECTIONS = {
    "": ("minimal", "no target folder found"),
    "file:.claude": ("claude", "detected .claude/ folder"),
    ".github": ("vscode", "detected .github/ folder"),
    ".claude": ("claude", "detected .claude/ folder"),
    ".cursor": ("cursor", "detected .cursor/ folder"),
    ".opencode": ("opencode", "detected .opencode/ folder"),
    ".codex": ("codex", "detected .codex/ folder"),
    ".gemini": ("gemini", "detected .gemini/ folder"),
    ".windsurf": ("windsurf", "detected .windsurf/ folder"),
    ".kiro": ("kiro", "detected .kiro/ folder"),
    ".grok": ("grok-build", "detected .grok/ folder"),
    ".github|.claude": ("all", "detected .github/ and .claude/ folders"),
    ".github|.cursor": ("all", "detected .github/ and .cursor/ folders"),
    ".github|.opencode": ("all", "detected .github/ and .opencode/ folders"),
    ".github|.codex": ("all", "detected .github/ and .codex/ folders"),
    ".github|.gemini": ("all", "detected .github/ and .gemini/ folders"),
    ".github|.windsurf": ("all", "detected .github/ and .windsurf/ folders"),
    ".github|.kiro": ("all", "detected .github/ and .kiro/ folders"),
    ".github|.grok": ("all", "detected .github/ and .grok/ folders"),
    ".claude|.cursor": ("all", "detected .claude/ and .cursor/ folders"),
    ".claude|.opencode": ("all", "detected .claude/ and .opencode/ folders"),
    ".claude|.codex": ("all", "detected .claude/ and .codex/ folders"),
    ".claude|.gemini": ("all", "detected .claude/ and .gemini/ folders"),
    ".claude|.windsurf": ("all", "detected .claude/ and .windsurf/ folders"),
    ".claude|.kiro": ("all", "detected .claude/ and .kiro/ folders"),
    ".claude|.grok": ("all", "detected .claude/ and .grok/ folders"),
    ".cursor|.opencode": ("all", "detected .cursor/ and .opencode/ folders"),
    ".cursor|.codex": ("all", "detected .cursor/ and .codex/ folders"),
    ".cursor|.gemini": ("all", "detected .cursor/ and .gemini/ folders"),
    ".cursor|.windsurf": ("all", "detected .cursor/ and .windsurf/ folders"),
    ".cursor|.kiro": ("all", "detected .cursor/ and .kiro/ folders"),
    ".cursor|.grok": ("all", "detected .cursor/ and .grok/ folders"),
    ".opencode|.codex": ("all", "detected .opencode/ and .codex/ folders"),
    ".opencode|.gemini": ("all", "detected .opencode/ and .gemini/ folders"),
    ".opencode|.windsurf": ("all", "detected .opencode/ and .windsurf/ folders"),
    ".opencode|.kiro": ("all", "detected .opencode/ and .kiro/ folders"),
    ".opencode|.grok": ("all", "detected .opencode/ and .grok/ folders"),
    ".codex|.gemini": ("all", "detected .codex/ and .gemini/ folders"),
    ".codex|.windsurf": ("all", "detected .codex/ and .windsurf/ folders"),
    ".codex|.kiro": ("all", "detected .codex/ and .kiro/ folders"),
    ".codex|.grok": ("all", "detected .codex/ and .grok/ folders"),
    ".gemini|.windsurf": ("all", "detected .gemini/ and .windsurf/ folders"),
    ".gemini|.kiro": ("all", "detected .gemini/ and .kiro/ folders"),
    ".gemini|.grok": ("all", "detected .gemini/ and .grok/ folders"),
    ".windsurf|.kiro": ("all", "detected .windsurf/ and .kiro/ folders"),
    ".windsurf|.grok": ("all", "detected .windsurf/ and .grok/ folders"),
    ".kiro|.grok": ("all", "detected .kiro/ and .grok/ folders"),
    "file:.github": ("vscode", "detected .github/ folder"),
    "file:.cursor": ("minimal", "no target folder found"),
}

_CROSS = {
    "agent-skills": {".github/skills/": ".agents/skills/"},
    "claude": {".github/skills/": ".claude/skills/", ".github/agents/": ".claude/agents/"},
    "codex": {".github/skills/": ".agents/skills/", ".github/agents/": ".codex/agents/"},
    "copilot": {".claude/skills/": ".github/skills/", ".claude/agents/": ".github/agents/"},
    "cursor": {".github/skills/": ".agents/skills/", ".github/agents/": ".cursor/agents/"},
    "devin": {".github/skills/": ".agents/skills/", ".github/agents/": ".devin/agents/"},
    "grok-bot": {".github/skills/": "agent-data/workflows/"},
    "grok-build": {".github/skills/": ".grok/skills/", ".github/agents/": ".grok/agents/"},
    "grok-cloud": {".github/skills/": ".grok/skills/"},
    "hermes": {".github/skills/": ".agents/skills/"},
    "openclaw": {".github/skills/": ".agents/skills/"},
    "opencode": {".github/skills/": ".agents/skills/", ".github/agents/": ".opencode/agents/"},
    "pi": {".github/skills/": ".agents/skills/"},
    "vscode": {".claude/skills/": ".github/skills/", ".claude/agents/": ".github/agents/"},
    "windsurf": {".github/skills/": ".agents/skills/", ".github/agents/": ".windsurf/skills/"},
}

# Intended delta: .grok joins the hidden tool trees (grok-build and grok-cloud deploy there).
_PLACEMENT = [
    ".agents",
    ".apm",
    ".claude",
    ".codex",
    ".cursor",
    ".devin",
    ".gemini",
    ".github",
    ".grok",
    ".kiro",
    ".opencode",
    ".pi",
    ".windsurf",
]


def test_signal_tables_match_previous_literals() -> None:
    assert td.SIGNAL_WHITELIST == _SIGNAL_WHITELIST
    assert td.CANONICAL_TARGETS_ORDERED == _CANONICAL_TARGETS_ORDERED
    assert td.CANONICAL_DEPLOY_DIRS == _CANONICAL_DEPLOY_DIRS
    assert td.CANONICAL_SIGNAL == _CANONICAL_SIGNAL


@pytest.mark.parametrize("target", sorted(_DESCRIPTIONS))
def test_target_description_matches_previous_literal(target: str) -> None:
    assert td.get_target_description(target) == _DESCRIPTIONS[target]


def test_agents_md_targets_match_previous_literal() -> None:
    names = [*TARGET_CAPABILITIES, "vscode", "agents", "all", "minimal", "bogus"]
    assert sorted(name for name in names if td.should_compile_agents_md(name)) == (
        _AGENTS_MD_TARGETS
    )


@pytest.mark.parametrize("folders", sorted(_DETECTIONS))
def test_detect_target_matches_previous_literal(tmp_path: Path, folders: str) -> None:
    kind, _, names = folders.partition(":")
    for name in (names if kind == "file" else folders).split("|"):
        if not name:
            continue
        if kind == "file":
            (tmp_path / name).write_text("x")
        else:
            (tmp_path / name).mkdir()
    assert td.detect_target(tmp_path) == _DETECTIONS[folders]


def test_pack_cross_maps_match_previous_literal() -> None:
    assert _CROSS_TARGET_MAPS == _CROSS


def test_placement_hidden_tool_trees_match_previous_literal() -> None:
    assert sorted(PLACEMENT_HIDDEN_TOOL_TREES) == _PLACEMENT


def test_native_plugin_harnesses_match_previous_literal() -> None:
    assert scopes.HARNESSES == ("claude", "copilot")
    assert scopes.PROJECT_SETTINGS_RELATIVE == {
        "claude": ".claude/settings.json",
        "copilot": ".github/copilot/settings.json",
    }


def test_agent_plugin_hosts_match_previous_literal() -> None:
    assert agent_plugin_host_names() == ("copilot",)


def test_detection_orders_cover_exactly_the_declaring_targets() -> None:
    """A target joins detection by declaring data AND appending its name."""
    caps = [c for c in TARGET_CAPABILITIES.values() if c.detection is not None]
    assert set(AUTO_DETECT_ORDER) == {c.name for c in caps if c.detection.detect_root}
    assert set(SIGNAL_SCAN_ORDER) == {c.name for c in caps if c.detection.detection_signals}
    assert set(TARGET_DISPLAY_ORDER) == {c.name for c in caps if c.detection.display_signal}


def test_pi_takes_no_native_plugin_route() -> None:
    """Pi has no documented native plugin loader: no admission, no settings writes."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    assert KNOWN_TARGETS["pi"].hosts_agent_plugins is False
    assert KNOWN_TARGETS["pi"].native_plugin_settings is None
    assert "pi" not in scopes.HARNESSES
    assert agent_plugin_host_names() == ("copilot",)


def test_apply_to_placement_walks_the_grok_root(tmp_path: Path) -> None:
    """An applyTo naming .grok/ reaches its files (red before .grok was registry-derived)."""
    from apm_cli.compilation.context_optimizer import ContextOptimizer
    from apm_cli.primitives.models import Instruction

    rules = tmp_path / ".grok" / "rules"
    rules.mkdir(parents=True)
    (rules / "style.md").write_text("x")
    instruction = Instruction(
        name="grok",
        file_path=tmp_path / "grok.instructions.md",
        description="d",
        apply_to=".grok/**/*.md",
        content="c",
    )
    optimizer = ContextOptimizer(base_dir=str(tmp_path))
    optimizer.optimize_instruction_placement([instruction])

    assert rules / "style.md" in optimizer._file_list_cache


def test_default_governance_dirs_keep_the_pre_registry_list_and_add_pi() -> None:
    """The unmanaged-files default scan order is user-visible; existing entries stay put."""
    from apm_cli.core.target_catalog import GOVERNANCE_SCAN_ORDER
    from apm_cli.integration.targets import KNOWN_TARGETS, default_governance_dirs

    declaring = {name for name, p in KNOWN_TARGETS.items() if p.governance_dirs}
    assert set(GOVERNANCE_SCAN_ORDER) == declaring
    assert default_governance_dirs() == (
        ".github/agents",
        ".github/instructions",
        ".github/hooks",
        ".cursor/rules",
        ".claude",
        ".opencode",
        ".kiro",
        ".pi",
        ".devin",
    )


def test_pi_user_root_variable_is_read_untrimmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pi 1.6.0 ``getAgentDir`` uses PI_CODING_AGENT_DIR as written (no trim), so a
    value ending in a space names a different directory than its stripped form."""
    from apm_cli.integration.targets import configured_user_root

    spaced = f"{tmp_path / 'pi-profile'} "
    monkeypatch.setenv("PI_CODING_AGENT_DIR", spaced)

    assert configured_user_root("pi") == Path(spaced)
