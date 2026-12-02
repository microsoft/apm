"""Write MCP server entries for registry targets with a JSON ``mcpServers`` file.

Targets declare the file in the target registry (``TargetProfile.mcp_json``).
How the harness reads values is its row in :mod:`apm_cli.mcp_env_reference`,
which also owns the refusal of values the harness would run. This module
applies the rest of the row: the server-name pattern, the expanded fields and
the spelling of a literal ``$``. A server is refused, never renamed, and a
``${VAR}`` placeholder in a field the harness does not expand refuses it. The
adapter judges refusals before render (``declared_refusal``, read through
``mcp_env_reference``) and encodes in its formatter, so writes and ownership
comparisons see one entry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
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


def declared_refusal(
    spec: McpJsonSpec, row: EnvReference, name: str, stdio: Mapping | None, info: Mapping
) -> str | None:
    """Reason the harness cannot hold this server, judged before render.

    *stdio* is the self-defined launcher with APM's plugin root already
    rendered; remote URLs come from *info*.
    """
    if row.name_pattern and not re.fullmatch(row.name_pattern, name):
        return f"its name does not match {row.name_pattern}"
    remotes = [r for r in info.get("remotes") or () if isinstance(r, Mapping)]
    declared = {
        "command": (stdio or {}).get("command"),
        "args": (stdio or {}).get("args"),
        "url": [remote.get("url") for remote in remotes],
    }
    for key, value in declared.items():
        if row.fields and key not in row.fields and _PLACEHOLDER.search(str(value or "")):
            return f"'{key}' holds a ${{VAR}} placeholder {spec.label} does not expand"
    return None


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
