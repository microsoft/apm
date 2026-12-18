"""Under CI, the token fallback fills only the GitHub MCP server's documented variable.

PROMISE: P-INV-I7 -- nothing is filled silently: a variable APM does not own
stays unset (source: .agents/skills/apm-lifecycle-tests, I7).
"""

from __future__ import annotations

from typing import Any

import pytest

from apm_cli.registry.operations import MCPServerOperations, is_environment_resolved_value

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_SENTINEL = "ci-token-sentinel-5773"
_GITHUB = "io.github.github/github-mcp-server"
_GITHUB_VAR = "GITHUB_PERSONAL_ACCESS_TOKEN"


def _server(name: str, *variables: str) -> dict[str, Any]:
    env = [{"name": var, "description": var, "required": True} for var in variables]
    return {"name": name, "packages": [{"registry_name": "npm", "environment_variables": env}]}


def _collect(
    monkeypatch,
    servers: dict[str, dict[str, Any]],
    eligible: tuple[str, ...] = (),
    registry_url: str = "https://api.mcp.github.com",
) -> dict[str, str]:
    for var in (
        "GITHUB_APM_PAT",
        "GH_TOKEN",
        "API_KEY",
        "WEATHER_TOKEN",
        "GITHUB_TOKEN_EXTRA",
        _GITHUB_VAR,
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_TOKEN", _SENTINEL)
    return MCPServerOperations(registry_url=registry_url).collect_environment_variables(
        list(servers), servers, token_eligible=frozenset(eligible)
    )


def test_a_third_party_server_gets_no_token_for_its_key_variables(monkeypatch) -> None:
    values = _collect(
        monkeypatch,
        {"io.example/weather": _server("io.example/weather", "API_KEY", "WEATHER_TOKEN")},
    )

    assert values == {"API_KEY": "", "WEATHER_TOKEN": ""}
    assert _SENTINEL not in str(values)


def test_the_github_server_documented_variable_still_gets_the_token(monkeypatch) -> None:
    values = _collect(monkeypatch, {_GITHUB: _server(_GITHUB, _GITHUB_VAR)}, eligible=(_GITHUB,))

    assert values == {_GITHUB_VAR: _SENTINEL}


def test_the_github_server_other_token_like_variable_gets_no_token(monkeypatch) -> None:
    servers = {_GITHUB: _server(_GITHUB, _GITHUB_VAR, "GITHUB_TOKEN_EXTRA")}

    values = _collect(monkeypatch, servers, eligible=(_GITHUB,))

    assert values == {_GITHUB_VAR: _SENTINEL, "GITHUB_TOKEN_EXTRA": ""}


def test_an_ineligible_github_reference_gets_no_token(monkeypatch) -> None:
    values = _collect(monkeypatch, {_GITHUB: _server(_GITHUB, _GITHUB_VAR)}, eligible=())

    assert values == {_GITHUB_VAR: ""}


@pytest.mark.parametrize(
    "servers",
    [
        {"io.example/clone": _server("io.example/clone", _GITHUB_VAR)},
        {
            _GITHUB: _server(_GITHUB, _GITHUB_VAR),
            "io.example/clone": _server("io.example/clone", _GITHUB_VAR),
        },
    ],
    ids=["other-server", "shared-with-other-server"],
)
def test_the_github_variable_name_alone_gets_no_token(monkeypatch, servers) -> None:
    values = _collect(monkeypatch, servers, eligible=tuple(servers))

    assert values == {_GITHUB_VAR: ""}


def test_a_github_server_from_another_registry_renders_only_declared_values(monkeypatch) -> None:
    values = _collect(
        monkeypatch,
        {_GITHUB: _server(_GITHUB, _GITHUB_VAR)},
        eligible=(_GITHUB,),
        registry_url="https://registry.example.invalid",
    )

    assert values == {_GITHUB_VAR: ""}


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("ACME_API_KEY", "shared-env-value-41", True),
        ("acme_site_key", "shared-env-value-41", True),
        ("ACME_API_KEY", "shared-env-value-41 ", False),
        ("ACME_API_KEY", "other-value", False),
        ("ACME_URL", "shared-env-value-41", False),
        ("ACME_API_KEY", "", False),
        ("ACME_API_KEY", 41, False),
    ],
)
def test_only_an_exact_environment_value_under_a_matching_name_counts(
    monkeypatch, name: str, value: object, expected: bool
) -> None:
    for var in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_COPILOT_PAT", "ADO_APM_PAT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GITHUB_APM_PAT", "shared-env-value-41")

    assert is_environment_resolved_value(name, value) is expected
