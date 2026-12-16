"""The MCP collision preflight never projects a render the install may prompt for (#4741)."""

from __future__ import annotations

import pytest

from apm_cli.install.mcp.collision_preflight import _needs_input

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]


@pytest.mark.parametrize(
    ("info", "prompts"),
    [
        ({"remotes": [{"type": "streamable-http", "url": "https://x.invalid/mcp"}]}, False),
        (
            {
                "remotes": [
                    {
                        "type": "streamable-http",
                        "url": "https://x.invalid/mcp",
                        "headers": [{"name": "X-Custom", "value": "${MISSING_VALUE}"}],
                    }
                ]
            },
            True,
        ),
        ({"remotes": [{"type": "sse", "url": "https://${HOST}/mcp"}]}, True),
        ({"docker": {"args": ["run", "${TOKEN}"]}}, True),
        ({"packages": [{"environment_variables": [{"name": "TOKEN"}]}]}, True),
        ({"packages": [{"runtime_arguments": [{"variables": {"org": {}}}]}]}, True),
        ({"packages": [{"registry_name": "npm", "name": "srv"}]}, False),
    ],
    ids=[
        "plain-remote",
        "header-placeholder",
        "url-placeholder",
        "docker-placeholder",
        "package-env",
        "runtime-variable",
        "plain-package",
    ],
)
def test_a_render_with_unresolved_inputs_is_left_to_the_install(info: dict, prompts: bool) -> None:
    assert _needs_input(info) is prompts


@pytest.mark.parametrize(
    ("native", "conflicts"),
    [
        ({"command": "npx", "args": ["-y", "pkg", "."]}, []),
        ({"command": "npx", "args": ["-y", "other"]}, ["fs (claude)"]),
    ],
    ids=["equal-by-default", "differing"],
)
def test_a_first_install_without_a_lockfile_projects_unowned_collisions(
    tmp_path, native: dict, conflicts: list[str]
) -> None:
    """With no lockfile yet, a declared server is compared as unowned: the user's entry
    equal to it by Claude's stdio default is no collision, a differing one is (#5478)."""
    import json
    from unittest.mock import MagicMock

    from apm_cli.install.mcp.collision_preflight import project_native_mcp_conflicts
    from apm_cli.models.dependency.mcp import MCPDependency

    config = tmp_path / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"fs": native}}), encoding="utf-8")
    before = config.read_bytes()
    dep = MCPDependency.from_dict(
        {
            "name": "fs",
            "registry": False,
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "pkg", "."],
        }
    )

    found = project_native_mcp_conflicts(
        [dep],
        ["claude"],
        lockfile=None,
        project_root=tmp_path,
        user_scope=False,
        logger=MagicMock(),
    )

    assert found == conflicts
    assert config.read_bytes() == before
