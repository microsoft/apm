"""Registry MCP JSON entries, encoded from the harness's env reference row."""

from __future__ import annotations

import pytest

from apm_cli.adapters.client.mcp_json_values import (
    McpJsonSpec,
    encode_mcp_server,
    encode_mcp_updates,
)
from apm_cli.mcp_env_reference import EnvKind, EnvReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-json-config-writer")]

SPEC = McpJsonSpec(
    adapter="m:C",
    config_file="mcp.json",
    label="Harness",
    evidence_url="u",
    allowed_keys=("command", "args", "env", "url", "headers"),
)
SHELL = EnvReference(
    EnvKind.INTERPOLATE,
    "${{{name}}}",
    ("env", "headers"),
    keep_literals=False,
    exec_prefix="!",
    literal_dollar="$$",
    name_pattern=r"[A-Za-z0-9_-]+",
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


def test_updates_keep_every_other_server_and_warn_once_per_refusal() -> None:
    warnings: list[str] = []
    kept = encode_mcp_updates(
        SPEC,
        SHELL,
        {"good": {"command": "c"}, "bad": {"url": "${U}"}, "b.ad": {"command": "c"}},
        warnings.append,
    )
    assert kept == {"good": {"command": "c"}}
    assert [w.split(":")[0] for w in warnings] == [
        "Refused MCP server 'bad' for Harness",
        "Refused MCP server 'b.ad' for Harness",
    ]
    assert all(w.endswith("; nothing written for it") for w in warnings)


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


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", _declaring_targets())
def test_every_declaring_target_keeps_the_proven_row(target: str, user_scope: bool) -> None:
    """A data edit that switches off a rule the encoder tests prove fails here."""
    from apm_cli.mcp_env_reference import env_reference

    assert env_reference(target, user_scope) == SHELL


@pytest.mark.parametrize("target", _declaring_targets())
def test_a_declared_value_the_harness_would_run_is_refused_before_render(target: str) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.mcp_env_reference import render_refusal

    client = ClientFactory.create_client(target, project_root=None, user_scope=False)
    info = {"name": "s", "_raw_stdio": {"command": "c", "env": {"K": "!touch x"}}}
    assert "starts with '!'" in (render_refusal(client, info) or "")
