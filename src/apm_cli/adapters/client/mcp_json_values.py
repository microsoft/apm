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
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ...mcp_env_reference import EnvReference

_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_VAR_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


def _placeholder_pattern(row: EnvReference) -> re.Pattern[str]:
    """Return the placeholder regex for ``${VAR}`` plus *row*'s own template spelling."""
    if not row.template or row.template == "${{{name}}}":
        return _PLACEHOLDER
    sentinel = "__APM_VAR__"
    rendered = row.template.format(name=sentinel)
    if sentinel not in rendered:
        return _PLACEHOLDER
    native = re.escape(rendered).replace(sentinel, _VAR_NAME)
    return re.compile(f"(?:{_PLACEHOLDER.pattern}|{native})")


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
    name_equivalent: tuple[str, ...] = ()
    """Name characters the harness treats as one: names differing only in them collide."""
    sse_type_key: str | None = None
    """Optional discriminator key emitted for SSE remotes (e.g. ``"transport"``); ``None`` refuses SSE."""
    sse_type_value: str | None = None
    """Discriminator value for SSE remotes when ``sse_type_key`` is set (e.g. ``"sse"``)."""


def _refusal(spec: McpJsonSpec, row: EnvReference, name: str, entry: Mapping) -> str | None:
    """The one check both judgements share: name pattern, then unexpanded placeholders."""
    if row.name_pattern and not re.fullmatch(row.name_pattern, name):
        return f"its name does not match {row.name_pattern}"
    pattern = _placeholder_pattern(row)
    for key, value in entry.items():
        written = not spec.allowed_keys or key in spec.allowed_keys
        if written and row.fields and key not in row.fields and pattern.search(str(value)):
            found = ", ".join(dict.fromkeys(pattern.findall(str(value))))
            return f"'{key}' holds a ${{VAR}} placeholder ({found}) {spec.label} does not expand"
    return None


def name_collision(spec: McpJsonSpec, name: str, existing: Iterable[str]) -> str | None:
    """Reason *name* collides with another server name the harness treats as the same."""
    if len(spec.name_equivalent) < 2:
        return None

    def fold(text: str) -> str:
        for char in spec.name_equivalent[1:]:
            text = text.replace(char, spec.name_equivalent[0])
        return text

    other = next((key for key in existing if key != name and fold(key) == fold(name)), None)
    if other is None:
        return None
    return f"{spec.label} treats it as the same server as '{other}'"


def declared_refusal(
    spec: McpJsonSpec, row: EnvReference, name: str, stdio: Mapping | None, info: Mapping
) -> str | None:
    """Reason the harness cannot hold this server, judged before render.

    *stdio* is the self-defined launcher with APM's plugin root already
    rendered; remote URLs come from *info*.
    """
    remotes = [r for r in info.get("remotes") or () if isinstance(r, Mapping)]
    declared = {**(stdio or {}), "url": [remote.get("url") for remote in remotes]}
    return _refusal(spec, row, name, declared)


def encode_mcp_server(
    spec: McpJsonSpec, row: EnvReference, name: str, entry: Mapping[str, Any]
) -> tuple[dict | None, str | None]:
    """Return ``(entry, None)`` to write, or ``(None, reason)`` to refuse the server."""
    out = {k: v for k, v in entry.items() if not spec.allowed_keys or k in spec.allowed_keys}
    reason = _refusal(spec, row, name, out)
    if reason:
        return None, reason
    if row.literal_dollar:
        pattern = _placeholder_pattern(row)
        for key in row.fields:
            if key in out:
                out[key] = _escape_field(out[key], row.literal_dollar, pattern)
    return out, None


def _escape_field(value: Any, literal: str, pattern: re.Pattern[str]) -> Any:
    if isinstance(value, dict):
        return {key: _escape(item, literal, pattern) for key, item in value.items()}
    if isinstance(value, list):  # registry ``[{name, value}]`` form
        return [
            {**item, "value": _escape(item["value"], literal, pattern)}
            if isinstance(item, dict) and "value" in item
            else item
            for item in value
        ]
    return value


def _escape(value: Any, literal: str, pattern: re.Pattern[str]) -> Any:
    if not isinstance(value, str):
        return value
    parts = re.split(f"({pattern.pattern})", value)
    return "".join(p if i % 2 else p.replace("$", literal) for i, p in enumerate(parts))
