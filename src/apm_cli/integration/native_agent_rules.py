"""Rules shared by the native agent renderers that skip what they cannot carry.

Gemini CLI and Antigravity agents are rendered from an allowlist of their
own keys. A source key whose loss would change what the agent may do blocks
deployment of that agent instead of being dropped silently.
"""

from __future__ import annotations

# Keys from other clients' agent formats whose loss would widen the agent's
# access or change its type: agent-scoped MCP servers, Claude deny lists,
# permission modes, hooks and worktree isolation
# (https://code.claude.com/docs/en/sub-agents), OpenCode permission rules
# (https://opencode.ai/docs/agents/), and Gemini CLI's agent-scoped
# ``mcp_servers`` and remote (A2A) agent keys
# (https://github.com/google-gemini/gemini-cli/blob/v0.70.0/docs/core/subagents.md).
FOREIGN_RESTRICTION_FIELDS: frozenset[str] = frozenset(
    {
        "mcpServers",
        "mcp-servers",
        "mcp_servers",
        "agent_card_url",
        "agent_card_json",
        "auth",
        "disallowedTools",
        "disallowed-tools",
        "permissionMode",
        "hooks",
        "isolation",
        "permissions",
        "permission",
    }
)

# Flags that restrict an agent only at one value: Cursor read-only mode
# (https://cursor.com/docs/context/subagents), Copilot manual-only selection,
# including the retired ``infer`` key
# (https://docs.github.com/en/copilot/reference/custom-agents-configuration),
# and OpenCode's disabled agent (https://opencode.ai/docs/agents/).
FOREIGN_RESTRICTION_FLAGS: tuple[tuple[str, bool], ...] = (
    ("readonly", True),
    ("disable-model-invocation", True),
    ("infer", False),
    ("disabled", True),
    ("disable", True),
)


def restriction_keys(fm: dict, fields: frozenset[str]) -> list[str]:
    """The restriction-bearing keys *fm* declares, as they appear in a warning."""
    found = sorted(str(k) for k in fm if k in fields)
    found += [f"{k}: {str(v).lower()}" for k, v in FOREIGN_RESTRICTION_FLAGS if fm.get(k) is v]
    return found
