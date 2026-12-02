"""Shared MCP JSON value encoding, parameterised by spec (security owner)."""

from __future__ import annotations

import pytest

from apm_cli.adapters.client.mcp_json_values import (
    McpJsonSpec,
    encode_mcp_server,
    encode_mcp_updates,
    exec_refusal,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-json-config-writer")]

_BASE = {"adapter": "m:C", "config_file": "mcp.json", "label": "Harness", "evidence_url": "u"}
OFF = McpJsonSpec(**_BASE)
SHELL = McpJsonSpec(
    **_BASE,
    allowed_keys=("command", "args", "env", "url", "headers"),
    interpolated_fields=("env", "headers"),
    exec_prefix="!",
    literal_dollar="$$",
    name_pattern=r"[A-Za-z0-9_-]+",
)


def test_a_spec_with_every_field_off_writes_entries_unchanged() -> None:
    entry = {"command": "!x", "args": ["${A}"], "env": {"K": "$5"}, "extra": 1}
    assert encode_mcp_server(OFF, "any.name@x", entry) == (entry, None)
    assert exec_refusal(OFF, {"env": {"K": "!x"}}) is None


@pytest.mark.parametrize(
    ("declared", "field"),
    [
        ({"_raw_stdio": {"command": "c", "env": {"K": "!touch x"}}}, "env.K"),
        ({"remotes": [{"url": "u", "headers": {"X-T": "!cat s"}}]}, "headers.X-T"),
        ({"remotes": [{"headers": [{"name": "X-T", "value": "!cat s"}]}]}, "headers.X-T"),
    ],
)
def test_declared_values_the_harness_would_execute_are_refused(declared, field) -> None:
    reason = exec_refusal(SHELL, declared)
    assert reason == f"'{field}' starts with '!', which Harness runs as a shell command"


def test_exec_prefix_outside_interpolated_fields_is_not_an_execution() -> None:
    assert exec_refusal(SHELL, {"_raw_stdio": {"command": "!x", "args": ["!y"]}}) is None


@pytest.mark.parametrize(
    ("name", "entry", "reason"),
    [
        ("ok", {"env": {"K": "!x"}}, "'env.K' starts with '!'"),
        ("ok", {"headers": {"H": "!x"}}, "'headers.H' starts with '!'"),
        ("ok", {"url": "http://h/${P}"}, "'url' holds a ${VAR} placeholder"),
        ("ok", {"command": "c", "args": ["--r", "${P}"]}, "'args' holds a ${VAR} placeholder"),
        ("a.b", {"command": "c"}, "its name does not match"),
        ("@s/n", {"command": "c"}, "its name does not match"),
    ],
)
def test_refused_servers_are_never_rewritten(name, entry, reason) -> None:
    encoded, why = encode_mcp_server(SHELL, name, entry)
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
    encoded, why = encode_mcp_server(SHELL, "ok", entry)
    assert why is None
    assert encoded == {
        "command": "c",
        "args": ["costs $5"],
        "env": {"P": "costs $$5", "B": "a$$HOME", "T": "${TOK}", "N": 3},
        "headers": {"H": "x$$y ${TOK} $$$$z"},
    }
    assert entry["env"]["P"] == "costs $5", "the caller's entry must not be mutated"


def test_updates_keep_every_other_server_and_warn_once_per_refusal() -> None:
    warnings: list[str] = []
    kept = encode_mcp_updates(
        SHELL,
        {"good": {"command": "c"}, "bad": {"env": {"K": "!x"}}, "b.ad": {"command": "c"}},
        warnings.append,
    )
    assert kept == {"good": {"command": "c"}}
    assert [w.split(":")[0] for w in warnings] == [
        "Refused MCP server 'bad' for Harness",
        "Refused MCP server 'b.ad' for Harness",
    ]
    assert all(w.endswith("; nothing written for it") for w in warnings)
