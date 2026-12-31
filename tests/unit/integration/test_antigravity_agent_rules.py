"""Pure Antigravity agent rules (#2990): target mapping, tool names and model tiers.

Tool names: https://antigravity.google/docs/hooks ("Supported tools").
Model tiers and frontmatter: https://antigravity.google/docs/subagents
"""

from __future__ import annotations

import pytest

from apm_cli.integration.agent_integrator import AgentIntegrator
from apm_cli.integration.antigravity_agent_rules import (
    ANTIGRAVITY_AGENT_TOOLS,
    is_antigravity_agent_model,
    is_antigravity_agent_tool,
)
from apm_cli.integration.hook_native_formats import ANTIGRAVITY_TOOL_NAMES
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-tg-009")]


def test_antigravity_profile_maps_agents_to_project_and_user_dirs() -> None:
    target = KNOWN_TARGETS["antigravity"]
    agents = target.primitives["agents"]
    assert (agents.subdir, agents.extension, agents.format_id) == (
        "agents",
        ".md",
        "antigravity_agent",
    )
    assert agents.deploy_root is None
    # Antigravity stays explicit-only.
    assert target.detect_by_dir is False
    assert target.root_dir == ".agents"

    user = target.for_scope(user_scope=True)
    assert user is not None
    assert user.root_dir == ".gemini/config"
    assert "agents" in user.primitives


def test_antigravity_agents_have_no_verbatim_destinations() -> None:
    # Drift replay may serve only byte copies; Antigravity agents are rendered.
    target = KNOWN_TARGETS["antigravity"]
    assert AgentIntegrator().verbatim_destinations(None, None, target) is None


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("read_file", True),
        ("write_file", True),
        ("edit_file", True),
        ("run_command", True),
        ("send_message", True),
        ("invoke_subagent", True),
        ("call_mcp_tool", True),
        ("generate_image", True),
        # Retired names the hooks doc says Antigravity no longer uses.
        ("view_file", False),
        ("write_to_file", False),
        ("replace_file_content", False),
        # Other clients' names are not mapped.
        ("Read", False),
        ("run_shell_command", False),
        ("mcp_github_create_issue", False),
        ("*", False),
        ("", False),
        (3, False),
    ],
)
def test_is_antigravity_agent_tool(value: object, valid: bool) -> None:
    assert is_antigravity_agent_tool(value) is valid


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("inherit", True),
        ("flash", True),
        ("pro", True),
        ("Flash", False),
        ("gemini-3-pro", False),
        ("claude-sonnet-4-5", False),
        ("", False),
        (None, False),
    ],
)
def test_is_antigravity_agent_model(value: object, valid: bool) -> None:
    assert is_antigravity_agent_model(value) is valid


def test_agent_tools_and_hook_matcher_tools_differ_only_as_documented() -> None:
    """Agent ``tools`` follow today's hooks page; hook matchers keep names agy 1.6.2
    still exposes. Pin the difference so neither list drifts silently."""
    assert {
        "call_mcp_tool",
        "list_resources",
        "read_resource",
    } == ANTIGRAVITY_AGENT_TOOLS - ANTIGRAVITY_TOOL_NAMES
    assert {
        "multi_replace_file_content",
        "list_dir",
        "find_by_name",
        "grep_search",
        "read_url_content",
        "list_permissions",
        "ask_permission",
    } == ANTIGRAVITY_TOOL_NAMES - ANTIGRAVITY_AGENT_TOOLS
