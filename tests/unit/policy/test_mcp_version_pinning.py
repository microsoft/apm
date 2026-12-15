"""``mcp.require_pinned_version``: which declared MCP server versions pin one release (#5542)."""

from __future__ import annotations

import pytest

from apm_cli.models.dependency.mcp import MCPDependency
from apm_cli.policy.mcp_version_pinning import check_mcp_pinned_version, unpinned_reason
from apm_cli.policy.parser import load_policy
from apm_cli.policy.schema import McpPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-policy-mcp-require-pinned-version")]

_ON = McpPolicy(require_pinned_version=True)


@pytest.mark.parametrize("version", ["1.2.3", "0.0.1", "1.2.3-rc.1", "1.2.3+build.5"])
def test_an_exact_semver_version_is_pinned(version: str) -> None:
    assert unpinned_reason(version) is None


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("1.2", "'1.2' is not an exact version"),
        ("v1.2.3", "'v1.2.3' is not an exact version"),
        ("01.2.3", "'01.2.3' is not an exact version"),
        ("=1.2.3", "version range '=1.2.3'"),
        ("1.2.3 - 1.4.0", "version range '1.2.3 - 1.4.0'"),
        ("1.2.X", "wildcard version '1.2.X'"),
        ("1.2.3-01", "'1.2.3-01' is not an exact version"),
        ("1.2.3-rc.01", "'1.2.3-rc.01' is not an exact version"),
        ("\uff11.2.3", "'\uff11.2.3' is not an exact version"),
    ],
)
def test_a_version_that_can_name_more_than_one_release_is_not_pinned(
    version: str, reason: str
) -> None:
    assert unpinned_reason(version) == f"{reason} (declare an exact version such as 1.2.3)"


def test_only_root_registry_servers_are_judged() -> None:
    transitive = MCPDependency(name="io.example/dep", version="latest", resolved_by="acme/pkg")
    self_defined = MCPDependency(
        name="local", registry=False, transport="stdio", command="tool", version="latest"
    )
    root = MCPDependency(name="io.example/root", version="^1")

    result = check_mcp_pinned_version([transitive, self_defined, root], _ON)

    assert result.passed is False
    assert result.details == [
        "io.example/root: version range '^1' (declare an exact version such as 1.2.3)"
    ]


def test_the_default_policy_judges_nothing() -> None:
    result = check_mcp_pinned_version([MCPDependency(name="io.example/root")], McpPolicy())

    assert result.passed is True
    assert result.details == []


def test_a_misspelled_key_under_mcp_warns() -> None:
    """A nested typo would leave the pin rule off; the parser names it (#6590)."""
    _policy, warnings = load_policy(
        "name: org\nversion: '1'\nenforcement: block\n"
        "mcp:\n  require_pined_version: true\n  x-note: kept\n"
    )

    assert warnings == [
        "Unknown policy key: 'mcp.require_pined_version' "
        "(did you mean 'mcp.require_pinned_version'?); it is ignored"
    ]
