"""Encode MCP server entries for harnesses that interpret config strings.

Single owner of the value-encoding decision for JSON ``mcpServers`` targets
declared in the target registry (``TargetProfile.mcp_json``). Every field of
:class:`McpJsonSpec` that drives encoding defaults to off, so a spec without
them writes entries unchanged. Refusal is the default disposition: a value a
harness would execute, a placeholder it would not expand, or a name it cannot
hold refuses that server; nothing is escaped into safety or renamed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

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
    interpolated_fields: tuple[str, ...] = ()
    """Fields whose string values the harness expands; empty means none."""
    exec_prefix: str | None = None
    """Value prefix the harness runs as a shell command: such a value is refused."""
    literal_dollar: str | None = None
    """Spelling of a literal ``$`` in interpolated fields (APM ``${VAR}`` kept)."""
    name_pattern: str | None = None
    """Full-match pattern a server name must satisfy."""

    def __post_init__(self) -> None:
        if (self.exec_prefix or self.literal_dollar) and not self.interpolated_fields:
            raise ValueError(
                "exec_prefix and literal_dollar apply to interpolated_fields; name them"
            )


def _interpolated(spec: McpJsonSpec, node: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield ``(field, value)`` for every leaf under the spec's interpolated keys."""
    if isinstance(node, Mapping) and path and {"name", "value"} <= node.keys():
        yield f"{path}.{node['name']}", node["value"]  # registry ``[{name, value}]`` form
    elif isinstance(node, Mapping):
        for key, value in node.items():
            if path:
                inside = f"{path}.{key}"
            elif key in spec.interpolated_fields:
                inside = key
            else:
                inside = ""
            yield from _interpolated(spec, value, inside)
    elif isinstance(node, list):
        for value in node:
            yield from _interpolated(spec, value, path)
    elif path:
        yield path, node


def exec_refusal(spec: McpJsonSpec, node: Any) -> str | None:
    """Reason to refuse a server with an interpolated value the harness would execute.

    Callers also judge the declared server, since an adapter may turn literals
    into runtime placeholders before the entry is encoded.
    """
    prefix = spec.exec_prefix
    return next(
        (
            f"'{field}' starts with '{prefix}', which {spec.label} runs as a shell command"
            for field, value in _interpolated(spec, node)
            if prefix and isinstance(value, str) and value.startswith(prefix)
        ),
        None,
    )


def encode_mcp_server(spec: McpJsonSpec, name: str, entry: Mapping[str, Any]):
    """Return ``(entry, None)`` to write, or ``(None, reason)`` to refuse the server."""
    if spec.name_pattern and not re.fullmatch(spec.name_pattern, name):
        return None, f"its name does not match {spec.name_pattern}"
    out = {k: v for k, v in entry.items() if not spec.allowed_keys or k in spec.allowed_keys}
    literal = [
        k
        for k, v in out.items()
        if spec.interpolated_fields
        and k not in spec.interpolated_fields
        and _PLACEHOLDER.search(str(v))
    ]
    reason = exec_refusal(spec, out) or (
        literal and f"'{literal[0]}' holds a ${{VAR}} placeholder {spec.label} does not expand"
    )
    if reason:
        return None, reason
    for key in spec.interpolated_fields if spec.literal_dollar else ():
        value = out.get(key)
        if isinstance(value, dict):
            out[key] = {f: _escape(v, spec.literal_dollar) for f, v in value.items()}
        elif isinstance(value, list):  # registry ``[{name, value}]`` form
            out[key] = [
                {**item, "value": _escape(item["value"], spec.literal_dollar)}
                if isinstance(item, dict) and "value" in item
                else item
                for item in value
            ]
    return out, None


def _escape(value: Any, literal: str) -> Any:
    if not isinstance(value, str):
        return value
    parts = re.split(f"({_PLACEHOLDER.pattern})", value)
    return "".join(p if i % 2 else p.replace("$", literal) for i, p in enumerate(parts))


def refusal_message(spec: McpJsonSpec, name: str, reason: str) -> str:
    return f"Refused MCP server '{name}' for {spec.label}: {reason}; nothing written for it"


def encode_mcp_updates(spec, updates: Mapping[str, Any], warn: Callable[[str], Any]) -> dict:
    """Encode every server in *updates*; warn once per refused server and drop it."""
    kept: dict = {}
    for name, entry in updates.items():
        encoded, reason = encode_mcp_server(spec, name, entry)
        if encoded is None:
            warn(refusal_message(spec, name, reason))
        else:
            kept[name] = encoded
    return kept
