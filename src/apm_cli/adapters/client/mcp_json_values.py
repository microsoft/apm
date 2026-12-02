"""Write MCP server entries for registry targets with a JSON ``mcpServers`` file.

Targets declare the file in the target registry (``TargetProfile.mcp_json``).
How the harness reads values is its row in :mod:`apm_cli.mcp_env_reference`,
which also owns the refusal of values the harness would run. This module
applies the rest of the row: the server-name pattern, the expanded fields and
the spelling of a literal ``$``. A server is refused, never renamed, and a
``${VAR}`` placeholder in a field the harness does not expand refuses it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ...mcp_env_reference import EnvReference

_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


@dataclass(frozen=True)
class McpJsonSpec:
    """A target whose MCP config is a JSON ``mcpServers`` file at its scope root."""

    adapter: str
    """``module:Class`` of the adapter that writes it."""
    config_file: str
    label: str
    evidence_url: str
    allowed_keys: tuple[str, ...] = ()
    """Server keys the harness reads; others are not written (empty: all)."""


def encode_mcp_server(
    spec: McpJsonSpec, row: EnvReference, name: str, entry: Mapping[str, Any]
) -> tuple[dict | None, str | None]:
    """Return ``(entry, None)`` to write, or ``(None, reason)`` to refuse the server."""
    if row.name_pattern and not re.fullmatch(row.name_pattern, name):
        return None, f"its name does not match {row.name_pattern}"
    out = {k: v for k, v in entry.items() if not spec.allowed_keys or k in spec.allowed_keys}
    if row.fields:
        for key, value in out.items():
            if key not in row.fields and _PLACEHOLDER.search(str(value)):
                return None, f"'{key}' holds a ${{VAR}} placeholder {spec.label} does not expand"
    if row.literal_dollar:
        for key in row.fields:
            if key in out:
                out[key] = _escape_field(out[key], row.literal_dollar)
    return out, None


def _escape_field(value: Any, literal: str) -> Any:
    if isinstance(value, dict):
        return {key: _escape(item, literal) for key, item in value.items()}
    if isinstance(value, list):  # registry ``[{name, value}]`` form
        return [
            {**item, "value": _escape(item["value"], literal)}
            if isinstance(item, dict) and "value" in item
            else item
            for item in value
        ]
    return value


def _escape(value: Any, literal: str) -> Any:
    if not isinstance(value, str):
        return value
    parts = re.split(f"({_PLACEHOLDER.pattern})", value)
    return "".join(p if i % 2 else p.replace("$", literal) for i, p in enumerate(parts))


def refusal_message(spec: McpJsonSpec, name: str, reason: str) -> str:
    return f"Refused MCP server '{name}' for {spec.label}: {reason}; nothing written for it"


def encode_mcp_updates(
    spec: McpJsonSpec, row: EnvReference, updates: Mapping[str, Any], warn: Callable[[str], Any]
) -> dict:
    """Encode every server in *updates*; warn once per refused server and drop it."""
    kept: dict = {}
    for name, entry in updates.items():
        encoded, reason = encode_mcp_server(spec, row, name, entry)
        if encoded is None:
            warn(refusal_message(spec, name, reason))
        else:
            kept[name] = encoded
    return kept
