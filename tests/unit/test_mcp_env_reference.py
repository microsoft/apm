"""Owner contract for MCP env references (``apm_cli.mcp_env_reference``, #5773)."""

from __future__ import annotations

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import (
    ENV_REFERENCES,
    EnvKind,
    EnvReference,
    env_reference,
    retired_placeholders,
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


def _antigravity_user(tmp_path, monkeypatch):
    from apm_cli.factory import ClientFactory

    monkeypatch.setenv("HOME", str(tmp_path))
    return ClientFactory.create_client("antigravity", project_root=tmp_path, user_scope=True)


@pytest.mark.parametrize(
    ("value", "resolved_env", "runtime_vars", "expected"),
    [
        # An inserted env value is never read again as a template.
        ("${TOKEN}", {"TOKEN": "literal-{o2}"}, {"o2": ""}, "literal-{o2}"),
        # A template value that is a reference is resolved once.
        ("{ref}", {"EX_SOURCE": "src-value"}, {"ref": "${EX_SOURCE}"}, "src-value"),
    ],
    ids=["env-value-keeps-braces", "template-value-reference-resolves"],
)
def test_templates_fill_before_references_resolve_once(
    tmp_path, monkeypatch, value, resolved_env, runtime_vars, expected
):
    adapter = _antigravity_user(tmp_path, monkeypatch)
    assert adapter._resolve_variable_placeholders(value, resolved_env, runtime_vars) == expected


def test_an_env_value_left_as_a_reference_is_not_a_value(tmp_path, monkeypatch):
    from apm_cli.mcp_env_reference import resolve_argument_references

    adapter = _antigravity_user(tmp_path, monkeypatch)
    monkeypatch.delenv("TOKEN", raising=False)
    with pytest.raises(ValueError, match="TOKEN"):
        resolve_argument_references("${TOKEN}", {"TOKEN": "${TOKEN}"}, adapter)
    monkeypatch.setenv("TOKEN", "host-value")
    resolved = resolve_argument_references(
        "${TOKEN}", {"TOKEN": "${TOKEN}"}, adapter, host_environment=True
    )
    assert resolved == "host-value"


def _heals(template: str, old: str, new: str) -> bool:
    """*old* written for a declaration spelling *template*, against the render *new*."""
    info = {"_raw_stdio": {"args": [template]}}
    return retired_placeholders({"args": [old]}, {"args": [new]}, info)


@pytest.mark.parametrize(
    ("template", "old", "new", "heals"),
    [
        ("--t=${T}", "--t=${T}", "--t=sek", True),
        ("${T}", "${T}-x", "sek", False),  # an append beside the placeholder
        ("--k=aXb:${T}", "--k=a.b:${T}", "--k=aXb:sek", False),  # a metacharacter is literal
        ("--o1={o1}", "--o1={o1}", "--o1=", True),  # an unset template renders empty
        ("${T}", "literal-{o2}", "literal-new", False),  # braces the declaration never spelled
        ("${A}${B}", "${A}${B}", "xy", True),  # adjacent placeholders
        ("ab${T}ba", "ab${T}ba", "aba", False),  # prefix and suffix would overlap
        ("${A}-${B}", "${A}-${B}", "x-y-z", True),
        ("${A}-${B}-${C}", "${A}-${B}-${C}", "x-y-z", True),  # middles found in order
    ],
)
def test_a_retired_placeholder_heals_only_its_exact_render(
    template: str, old: str, new: str, heals: bool
) -> None:
    assert _heals(template, old, new) is heals


def test_another_field_edit_is_not_a_retired_placeholder() -> None:
    info = {"_raw_stdio": {"args": ["${T}"]}}
    native = {"command": "edited", "args": ["${T}"]}

    assert retired_placeholders(native, {"command": "npx", "args": ["sek"]}, info) is False


# -- the user-scope remedy a skip notice prints (#6673) --------------------------


@pytest.mark.parametrize(
    "hostile", ["io.github.a/b;touch pwned", "io.github.a/$(id)", "~/b", "io.github.a/b c"]
)
def test_a_server_name_that_is_not_a_plain_shell_word_never_reaches_the_command(
    tmp_path, hostile: str
) -> None:
    from apm_cli.adapters.client.codex import CodexClientAdapter
    from apm_cli.mcp_env_reference import argument_variable_notice

    notice = argument_variable_notice(CodexClientAdapter(project_root=tmp_path), hostile, "FOO")

    remedy = notice.split("to install it at user scope", 1)[1]
    assert hostile not in remedy, notice
    assert remedy.splitlines()[-1].strip() == "apm install -g --target codex", notice


@pytest.mark.parametrize(
    ("declaration", "command"),
    [
        (None, "apm install -g --mcp io.github.a/b --target codex"),
        (
            {"name": "io.github.a/b", "registry": "https://mcp.example.com", "transport": "stdio"},
            "apm install -g --mcp io.github.a/b --target codex --registry "
            "https://mcp.example.com --transport stdio",
        ),
        ({"name": "io.github.a/b", "package": "pypi"}, "apm install -g --target codex"),
        ({"name": "io.github.a/b", "registry": "https://u:p@mcp.example.com"}, None),
    ],
    ids=["registry-name", "declared-flags", "package-copied", "unprintable-registry"],
)
def test_the_notice_prints_the_owner_s_command_alone_on_its_last_line(
    tmp_path, declaration: dict | None, command: str | None
) -> None:
    from apm_cli.adapters.client.codex import CodexClientAdapter
    from apm_cli.mcp_env_reference import argument_variable_notice, user_scope_remedy

    remedy = user_scope_remedy("io.github.a/b", "codex", declaration)
    notice = argument_variable_notice(
        CodexClientAdapter(project_root=tmp_path), "io.github.a/b", "FOO", declaration
    )

    assert notice.splitlines()[-1] == f"    {remedy.command}", notice
    assert notice.splitlines()[-2].endswith("run:"), notice
    assert remedy.command == (command or "apm install -g --target codex")
    assert (remedy.declare_in is None) is (command is not None and "--mcp" in command)
    assert "u:p@" not in notice


def test_the_remedy_registry_oracle_never_matches_a_printed_credential() -> None:
    """The cells' URL oracle (#6738) compares userinfo, query and fragment as well."""
    from tests.utils.user_scope_remedy import REGISTRY_SLOT, registry_flag, same_registry

    expected = "https://mcp.example.com/v0"
    for printed in (
        "https://user:TOKEN@mcp.example.com/v0",
        "https://mcp.example.com/v0?token=T",
        "https://mcp.example.com/v0#T",
        "https://mcp.example.com:8443/v0",
        "https://mcp.example.com/v0;variant=other",
    ):
        url, _ = registry_flag(f"apm install -g --mcp a/b --target codex --registry {printed}")
        assert not same_registry(url, expected), printed
    url, argv = registry_flag(f"apm install -g --mcp a/b --target codex --registry {expected}/")
    assert same_registry(url, expected)
    assert argv == [
        "apm",
        "install",
        "-g",
        "--mcp",
        "a/b",
        "--target",
        "codex",
        "--registry",
        REGISTRY_SLOT,
    ]
    # The flag keeps its place: a --registry that splits --target from its value
    # is not the remedy the cells expect (#6738).
    _, misplaced = registry_flag(f"apm install -g --mcp a/b --target --registry {expected} codex")
    assert misplaced != argv
    assert misplaced[misplaced.index("--target") + 1] == "--registry"
    # --registry is an install option: before the subcommand it is no remedy at all.
    with pytest.raises(ValueError, match="apm install"):
        registry_flag(f"apm --registry {expected} install -g --mcp a/b --target codex")
