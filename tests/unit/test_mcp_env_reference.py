"""Owner contract for MCP env references (``apm_cli.mcp_env_reference``, #5773)."""

from __future__ import annotations

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import (
    ENV_REFERENCES,
    EnvKind,
    EnvReference,
    env_reference,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"kind": EnvKind.INTERPOLATE, "template": "${{{name}}}", "exec_prefix": "!"}, "fields"),
        (
            {"kind": EnvKind.INTERPOLATE, "template": "${{{name}}}", "literal_dollar": "$$"},
            "fields",
        ),
        ({"kind": EnvKind.INTERPOLATE}, "template"),
        ({"kind": EnvKind.FORWARD_BY_NAME, "template": "${{{name}}}"}, "template"),
    ],
)
def test_rows_fail_closed(kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        EnvReference(**kwargs)


def test_every_mcp_target_has_an_explicit_row_per_scope() -> None:
    mcp_targets = {name for name, profile in KNOWN_TARGETS.items() if "mcp" in str(profile)}
    for target in mcp_targets & {t for t, _ in ENV_REFERENCES}:
        assert (target, "project") in ENV_REFERENCES and (target, "user") in ENV_REFERENCES
    assert env_reference("gemini", False).kind is EnvKind.INTERPOLATE
    assert env_reference("codex", True).kind is EnvKind.FORWARD_BY_NAME
    assert env_reference("windsurf", True).kind is EnvKind.RESOLVES_AT_INSTALL
    assert env_reference("claude", True) == env_reference("claude", False)
    assert env_reference("unknown-harness", False).kind is EnvKind.RESOLVES_AT_INSTALL


@pytest.mark.parametrize(
    ("value", "bound", "refused"),
    [
        ("${CLAUDE_PLUGIN_ROOT}/bin", True, False),
        ("${CLAUDE_PLUGIN_ROOT}/bin", False, True),
        ("${CLAUDE_PLUGIN_ROOT}/${OTHER}", True, True),
        ("${K}", False, False),
        ("${K}", True, False),
    ],
    ids=[
        "plugin-root-bound",
        "plugin-root-unbound",
        "plugin-root-plus-renamed",
        "same-name",
        "same-name-root-bound",
    ],
)
def test_codex_forward_check_judges_rendered_values(
    tmp_path, value: str, bound: bool, refused: bool
) -> None:
    """The refusal sees the plugin-root render the Codex writer uses (#5777)."""
    from apm_cli.adapters.client.codex import CodexClientAdapter
    from apm_cli.deps.plugin_root_render import PLUGIN_ROOT_INFO_KEY
    from apm_cli.mcp_env_reference import render_refusal

    info = {"name": "srv", "_raw_stdio": {"command": "node", "args": [], "env": {"K": value}}}
    if bound:
        info[PLUGIN_ROOT_INFO_KEY] = str(tmp_path / "pkg")
    adapter = CodexClientAdapter(project_root=tmp_path)

    assert (render_refusal(adapter, info) is not None) is refused


def _registry_info(variable: dict) -> dict:
    return {
        "name": "srv",
        "packages": [
            {
                "registry_type": "npm",
                "identifier": "@hc/srv",
                "version": "1.0.0",
                "transport": {"type": "stdio"},
                "package_arguments": [
                    {
                        "type": "named",
                        "name": "--key",
                        "value": "{api_key}",
                        "variables": {"api_key": variable},
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    ("variable", "field"),
    [
        pytest.param({"isSecret": True}, "args", id="secret"),
        pytest.param({"isSecret": True, "default": "hc"}, "args", id="secret-with-default"),
        pytest.param({"isSecret": False}, "args", id="no-declared-value"),
        pytest.param({"isSecret": False, "value": "public"}, None, id="declared-value"),
        pytest.param({"isSecret": False, "default": "public"}, None, id="declared-default"),
    ],
)
def test_a_no_references_row_judges_runtime_variables_by_provenance(
    tmp_path, variable: dict, field: str | None
) -> None:
    """A registry runtime variable APM would fill from the environment is refused (#5911)."""
    from apm_cli.adapters.client.antigravity import AntigravityClientAdapter
    from apm_cli.mcp_env_reference import render_refusal

    adapter = AntigravityClientAdapter(project_root=tmp_path, user_scope=False)

    reason = render_refusal(adapter, _registry_info(variable))

    assert reason == (None if field is None else f"its {field} value comes from the environment")
    assert "_runtime_env_substitution_override" not in adapter.__dict__


def test_the_probe_keeps_a_callers_override(tmp_path) -> None:
    """The reference-mode probe restores an override a caller set (#5911)."""
    from apm_cli.adapters.client.antigravity import AntigravityClientAdapter
    from apm_cli.mcp_env_reference import render_refusal

    adapter = AntigravityClientAdapter(project_root=tmp_path, user_scope=False)
    adapter._supports_runtime_env_substitution = False

    render_refusal(adapter, _registry_info({"isSecret": True}))

    assert adapter.__dict__["_runtime_env_substitution_override"] is False


@pytest.mark.parametrize(
    ("variable", "runtime_vars", "user_scope", "refused"),
    [
        pytest.param({"isRequired": True}, {}, False, True, id="unanswered"),
        pytest.param({"isRequired": True}, {"v": "answer"}, False, False, id="answered"),
        pytest.param({"isRequired": False}, {}, False, False, id="optional"),
        pytest.param({"isRequired": True}, {}, True, False, id="user-scope"),
        pytest.param({"isRequired": True, "default": "d"}, {}, False, False, id="declared"),
    ],
)
def test_a_project_variable_with_no_value_skips_the_server(
    tmp_path, variable: dict, runtime_vars: dict, user_scope: bool, refused: bool
) -> None:
    """Off a terminal, a required project variable with no declared value is skipped (#5911)."""
    from apm_cli.adapters.client.claude import ClaudeClientAdapter
    from apm_cli.mcp_env_reference import _refusal

    adapter = ClaudeClientAdapter(project_root=tmp_path, user_scope=user_scope)
    info = {"packages": [{"runtime_arguments": [{"value": "{v}", "variables": {"v": variable}}]}]}

    refusal = _refusal(adapter, info, runtime_vars)

    assert (refusal is not None) is refused
    if refused:
        assert refusal[0] == (
            "its args value has no declared default, and this project file is shared"
        )


def test_declared_package_environment_variables_count_as_environment_sourced() -> None:
    """The declared-source check names env for a package's environment variables (#5911).

    The reference-mode render reports the same field today; this pins the
    declared check on its own, so neither source can silently disappear.
    """
    from apm_cli.mcp_env_reference import _declared_runtime_sources

    info = {
        "name": "srv",
        "packages": [
            {
                "registry_type": "npm",
                "identifier": "@hc/srv",
                "transport": {"type": "stdio"},
                "environment_variables": [{"name": "HC_KEY", "default": "hc"}],
            }
        ],
    }

    assert _declared_runtime_sources(info) == {"env"}
    assert _declared_runtime_sources({**info, "is_self_defined": True}) == set()


def _secret_package(registry_name: str) -> dict:
    variables = {"token": {"isRequired": True, "isSecret": True}}
    return {
        "registry_name": registry_name,
        "name": f"{registry_name}-srv",
        "runtime_arguments": [{"value": "{token}", "variables": variables}],
    }


@pytest.mark.parametrize(
    ("target", "server_info", "refused"),
    [
        pytest.param(
            "claude",
            {"remotes": [{"url": "https://mcp.example/x"}], "packages": [_secret_package("npm")]},
            False,
            id="remote-rendered",
        ),
        pytest.param(
            "codex",
            {"remotes": [{"url": "https://mcp.example/x"}], "packages": [_secret_package("npm")]},
            True,
            id="package-rendered",
        ),
        pytest.param(
            "claude",
            {"packages": [{"registry_name": "npm", "name": "npm-srv"}, _secret_package("pypi")]},
            False,
            id="secret-in-unselected-package",
        ),
        pytest.param(
            "claude",
            {"packages": [{"registry_name": "pypi", "name": "pypi-srv"}, _secret_package("npm")]},
            True,
            id="secret-in-selected-package",
        ),
    ],
)
def test_the_project_gate_judges_only_what_the_target_renders(
    tmp_path, target: str, server_info: dict, refused: bool
) -> None:
    """A secret in a package the target does not render does not skip the server (#5911)."""
    from apm_cli.adapters.client.claude import ClaudeClientAdapter
    from apm_cli.adapters.client.codex import CodexClientAdapter
    from apm_cli.mcp_env_reference import _refusal

    adapter_class = {"claude": ClaudeClientAdapter, "codex": CodexClientAdapter}[target]
    adapter = adapter_class(project_root=tmp_path, user_scope=False)

    refusal = _refusal(adapter, server_info, {})

    assert (refusal is not None) is refused, refusal


def test_a_malformed_package_list_fails_closed(tmp_path) -> None:
    """When the target cannot select a package, every package is judged (#5911)."""
    from apm_cli.adapters.client.claude import ClaudeClientAdapter
    from apm_cli.mcp_env_reference import _refusal

    adapter = ClaudeClientAdapter(project_root=tmp_path, user_scope=False)
    malformed = {"registry_name": ["pypi"], "name": "malformed-srv"}
    server_info = {"packages": [malformed, _secret_package("npm")]}
    with pytest.raises(ValueError, match="registry_name must be a string"):
        adapter._select_best_package(server_info["packages"])

    refusal = _refusal(adapter, server_info, {})

    assert refusal is not None
    assert refusal[0] == "its args value is a secret, and this project file is shared"
