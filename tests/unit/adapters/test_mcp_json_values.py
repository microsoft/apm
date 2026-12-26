"""Registry MCP JSON entries, encoded from the harness's env reference row."""

from __future__ import annotations

import pytest

from apm_cli.adapters.client.mcp_json_values import (
    McpJsonSpec,
    declared_refusal,
    encode_mcp_server,
    name_collision,
)
from apm_cli.mcp_env_reference import EnvKind, EnvReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-json-config-writer")]

SPEC = McpJsonSpec(
    adapter="m:C",
    config_file="mcp.json",
    label="Harness",
    evidence_url="u",
    allowed_keys=("command", "args", "env", "cwd", "url", "headers"),
)
SHELL = EnvReference(
    EnvKind.INTERPOLATE,
    "${{{name}}}",
    ("env", "headers"),
    keep_literals=False,
    exec_prefix="!",
    literal_dollar="$$",
    name_pattern=r"[A-Za-z0-9_-]+",
    warns_unexpanded_arguments=True,
    refuses_argument_variables=True,
)
RESOLVES = EnvReference(EnvKind.RESOLVES_AT_INSTALL)


def test_a_row_without_rules_writes_allowed_keys_unchanged() -> None:
    entry = {"command": "!x", "args": ["${A}"], "env": {"K": "$5"}, "extra": 1}
    expected = {k: v for k, v in entry.items() if k != "extra"}
    assert encode_mcp_server(SPEC, RESOLVES, "any.name@x", entry) == (expected, None)


@pytest.mark.parametrize(
    ("name", "entry", "reason"),
    [
        ("ok", {"url": "http://h/${P}"}, "'url' holds a ${VAR} placeholder"),
        ("ok", {"command": "c", "args": ["--r", "${P}"]}, "'args' holds a ${VAR} placeholder"),
        ("a.b", {"command": "c"}, "its name does not match"),
        ("@s/n", {"command": "c"}, "its name does not match"),
    ],
)
def test_refused_servers_are_never_rewritten(name, entry, reason) -> None:
    encoded, why = encode_mcp_server(SPEC, SHELL, name, entry)
    assert encoded is None
    assert why.startswith(reason)


def test_literal_dollars_are_escaped_and_placeholders_kept() -> None:
    entry = {
        "command": "c",
        "args": ["costs $5"],
        "env": {"P": "costs $5", "B": "a$HOME", "T": "${TOK}", "N": 3},
        "headers": {"H": "x$y ${TOK} $$z"},
        "autoApprove": ["t"],
    }
    encoded, why = encode_mcp_server(SPEC, SHELL, "ok", entry)
    assert why is None
    assert encoded == {
        "command": "c",
        "args": ["costs $5"],
        "env": {"P": "costs $$5", "B": "a$$HOME", "T": "${TOK}", "N": 3},
        "headers": {"H": "x$$y ${TOK} $$$$z"},
    }
    assert entry["env"]["P"] == "costs $5", "the caller's entry must not be mutated"


def test_registry_list_form_is_escaped() -> None:
    entry = {
        "command": "c",
        "env": [{"name": "P", "value": "costs $5"}, {"name": "T", "value": "${T}"}],
    }
    encoded, why = encode_mcp_server(SPEC, SHELL, "ok", entry)
    assert why is None
    assert encoded["env"] == [{"name": "P", "value": "costs $$5"}, {"name": "T", "value": "${T}"}]


@pytest.mark.parametrize(
    ("name", "stdio", "info", "reason"),
    [
        ("a.b", {"command": "c"}, {}, "its name does not match"),
        ("ok", {"command": "c", "args": ["${P}"]}, {}, "'args' holds a ${VAR} placeholder"),
        ("ok", None, {"remotes": [{"url": "http://h/${P}"}]}, "'url' holds a ${VAR}"),
        ("ok", {"command": "c", "cwd": "${W}"}, {}, "'cwd' holds a ${VAR} placeholder"),
    ],
)
def test_declared_values_the_harness_cannot_hold_are_refused(name, stdio, info, reason) -> None:
    assert (declared_refusal(SPEC, SHELL, name, stdio, info) or "").startswith(reason)


def test_declared_values_the_harness_can_hold_pass() -> None:
    stdio = {"command": "/abs/plugin/run", "args": ["--x"], "env": {"K": "${K}"}}
    info = {"remotes": [{"url": "http://h/mcp", "headers": {"H": "${T}"}}]}
    assert declared_refusal(SPEC, SHELL, "ok_name-1", stdio, info) is None


def test_env_prefixed_placeholder_is_limited_to_targets_declaring_it() -> None:
    """Pi keeps ``${VAR}`` only; targets declaring ``${env:VAR}`` match that spelling too."""
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.mcp_env_reference import env_reference

    # Pi control: ${env:NAME} is not a Pi placeholder, so $ is escaped and args are not refused
    # by _refusal's ${VAR} check.
    pi_spec = KNOWN_TARGETS["pi"].mcp_json
    pi_row = env_reference("pi", False)
    encoded, why = encode_mcp_server(
        pi_spec, pi_row, "ok", {"command": "c", "env": {"K": "${env:TOK}"}}
    )
    assert why is None
    assert encoded["env"]["K"] == "$${env:TOK}"
    assert (
        declared_refusal(pi_spec, pi_row, "ok", {"command": "c", "args": ["${env:P}"]}, {}) is None
    )

    # Devin declares ${env:NAME}: unexpanded fields refuse it, expanded fields keep it.
    devin_spec = KNOWN_TARGETS["devin"].mcp_json
    devin_row = env_reference("devin", False)
    reason = declared_refusal(
        devin_spec, devin_row, "ok", {"command": "c", "args": ["${env:P}"]}, {}
    )
    assert reason and "${env:P}" in reason
    devin_encoded, devin_why = encode_mcp_server(
        devin_spec, devin_row, "ok", {"command": "c", "env": {"K": "${env:TOK}"}}
    )
    assert devin_why is None
    assert devin_encoded["env"]["K"] == "${env:TOK}"


@pytest.mark.parametrize(
    ("name", "existing", "other"),
    [
        ("tools-db", ["tools_db", "x"], "tools_db"),
        ("tools_db", ["tools-db"], "tools-db"),
        ("tools-db", ["tools-db"], None),  # the same server, not a collision
        ("tools-db", ["toolsdb", "tools.db"], None),
    ],
)
def test_names_the_harness_treats_as_one_collide(name, existing, other) -> None:
    spec = McpJsonSpec("m:C", "mcp.json", "Harness", "u", name_equivalent=("-", "_"))
    reason = name_collision(spec, name, existing)
    assert (reason is None) == (other is None)
    if other:
        assert f"same server as '{other}'" in reason
    assert name_collision(SPEC, name, existing) is None, "no rule, no collision"


def _declared_adapters() -> list[str]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    return [p.mcp_json.adapter for p in KNOWN_TARGETS.values() if p.mcp_json is not None]


def test_registry_declared_adapters_live_in_the_client_package_and_import() -> None:
    """The factory imports each by string path, so it must exist where the build looks."""
    import importlib

    specs = _declared_adapters()
    assert specs
    for spec in specs:
        module, _, attr = spec.partition(":")
        assert module.startswith("apm_cli.adapters.client."), spec
        assert isinstance(getattr(importlib.import_module(module), attr), type), spec


def test_the_binary_build_freezes_every_client_adapter_module() -> None:
    """PyInstaller cannot follow the factory's string imports; the spec collects the package."""
    import ast
    from pathlib import Path

    spec = Path(__file__).resolve().parents[3] / "build" / "apm.spec"
    collected = {
        node.args[0].value
        for node in ast.walk(ast.parse(spec.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "collect_submodules"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert "apm_cli.adapters.client" in collected


def _declaring_targets() -> list[str]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    return sorted(name for name, p in KNOWN_TARGETS.items() if p.mcp_json is not None)


_SHELL_DECLARING_TARGETS = ("pi",)


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", _SHELL_DECLARING_TARGETS)
def test_every_declaring_target_keeps_the_proven_row(target: str, user_scope: bool) -> None:
    """A data edit that switches off a rule the encoder tests prove fails here."""
    from apm_cli.mcp_env_reference import env_reference

    assert env_reference(target, user_scope) == SHELL


_EXEC_VALUES = {
    "env": {"_raw_stdio": {"command": "c", "env": {"K": "!touch x"}}},
    "header-list": {"remotes": [{"url": "u", "headers": [{"name": "H", "value": "!echo x"}]}]},
    "header-mapping": {"remotes": [{"url": "u", "headers": {"H": "!echo x"}}]},
}


@pytest.mark.parametrize("arg", ["${P}", "${env:P}", "<P>"])
@pytest.mark.parametrize("target", _SHELL_DECLARING_TARGETS)
def test_an_args_placeholder_in_any_spelling_is_refused_before_render(
    target: str, arg: str
) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    info = {"name": "s", "_raw_stdio": {"command": "c", "args": ["--r", arg]}}
    assert "'args' holds a ${VAR} placeholder" in (render_refusal(client, info) or "")


_DOCKER = {"registry_name": "docker", "name": "ghcr.io/x/img", "version": "1"}


@pytest.mark.parametrize(("env", "refused"), [([{"name": "TOKEN"}], True), ([], False)])
@pytest.mark.parametrize("target", _SHELL_DECLARING_TARGETS)
def test_a_registry_launcher_is_judged_with_its_generated_args(
    target: str, env: list, refused: bool
) -> None:
    """Docker env forwarding generates "-e TOKEN=${TOKEN}" in args: refused before render."""
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    info = {"name": "io.x/dock", "packages": [{**_DOCKER, "environment_variables": env}]}
    reason = render_refusal(client, info) or ""
    assert ("'args' holds a ${VAR} placeholder" in reason) is refused, reason


@pytest.mark.parametrize(
    ("urls", "refused"),
    [
        (["http://h/mcp", "http://h/${TENANT}"], False),  # only the selected remote is written
        (["http://h/${TENANT}", "http://h/mcp"], True),
    ],
)
@pytest.mark.parametrize("target", _SHELL_DECLARING_TARGETS)
def test_only_the_selected_remote_is_judged(target: str, urls: list, refused: bool) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    info = {"name": "s", "remotes": [{"transport_type": "http", "url": u} for u in urls]}
    reason = render_refusal(client, info)
    assert (reason is not None) is refused, reason


@pytest.mark.parametrize("target", _declaring_targets())
def test_a_malformed_registry_package_is_left_to_its_own_server(target: str) -> None:
    """An unusable package payload refuses nothing here; the write path reports that server."""
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    assert render_refusal(client, {"name": "s", "packages": ["not-a-mapping"]}) is None


@pytest.mark.parametrize("shape", sorted(_EXEC_VALUES))
@pytest.mark.parametrize("target", _SHELL_DECLARING_TARGETS)
def test_a_declared_value_the_harness_would_run_is_refused_before_render(
    target: str, shape: str
) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    info = {"name": "s", **_EXEC_VALUES[shape]}
    assert "starts with '!'" in (render_refusal(client, info) or "")
