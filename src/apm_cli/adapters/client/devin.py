"""Devin CLI and Devin Desktop implementation of MCP client adapter.

Devin reads MCP configuration from ``.devin/mcp_config.json`` at project
scope and ``~/.config/devin/mcp_config.json`` (or
``$XDG_CONFIG_HOME/devin/mcp_config.json`` on POSIX, ``%APPDATA%/devin/mcp_config.json``
on Windows) at user scope.  The schema uses a ``mcpServers`` object supporting
stdio (``command`` / ``args`` / ``env``), remote HTTP/SSE (``url`` /
``transport`` / ``headers``), and pre-registered OAuth fields
(``oauthClientId`` / ``oauthClientSecret`` / ``oauthResource`` /
``oauthScopes``).

Ref: https://docs.devin.ai/cli/extensibility/mcp/configuration
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

from ...integration.targets import KNOWN_TARGETS, resolve_user_root
from ...mcp_transport import TRANSPORT_SSE, TRANSPORT_STREAMABLE_HTTP
from ._remote_shapes import RemoteShape
from .kiro import KiroClientAdapter

_DEVIN_OAUTH_STRING_FIELDS: tuple[str, ...] = (
    "oauthClientId",
    "oauthClientSecret",
    "oauthResource",
)


class DevinClientAdapter(KiroClientAdapter):
    """Writes ``<scope root>/mcp_config.json`` for Devin CLI and Devin Desktop."""

    @classmethod
    @functools.cache
    def for_target(cls, name: str) -> type:
        """Bind this adapter to registry target *name*."""
        spec = KNOWN_TARGETS[name].mcp_json
        # Devin connects over Streamable HTTP by default (``transport``
        # omitted or ``"http"``) and uses ``transport: "sse"`` for legacy SSE.
        shape = RemoteShape(
            runtime=name,
            label=spec.label,
            url_keys={TRANSPORT_STREAMABLE_HTTP: "url", TRANSPORT_SSE: "url"},
            type_key="transport",
            type_values={TRANSPORT_STREAMABLE_HTTP: None, TRANSPORT_SSE: "sse"},
            evidence_url=spec.evidence_url,
        )
        attrs = {
            "target_name": name,
            "_client_label": spec.label,
            "mcp_json_spec": spec,
            "remote_shape": shape,
            "__module__": cls.__module__,
        }
        return type(cls.__name__, (cls,), attrs)

    def _format_runtime_env_placeholder(self, var_name: str) -> str:
        """Format env placeholder in Devin's native ``${env:VAR}`` syntax."""
        return f"${{env:{var_name}}}"

    def _format_kiro_server(
        self,
        server_info: dict[str, Any],
        env_overrides: dict[str, str] | None = None,
        runtime_vars: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        config = super()._format_kiro_server(server_info, env_overrides, runtime_vars)
        if isinstance(config, dict):
            for key in _DEVIN_OAUTH_STRING_FIELDS:
                val = config.get(key)
                if isinstance(val, str):
                    config[key] = self._resolve_env_variable(key, val, env_overrides)
        return config

    def _get_kiro_root(self) -> Path:
        if self.user_scope:
            return resolve_user_root(self.target_name)
        return self.project_root / KNOWN_TARGETS[self.target_name].root_dir

    def get_config_path(self) -> str:
        spec = getattr(self, "mcp_json_spec", None)
        filename = spec.config_file if spec is not None else "mcp_config.json"
        return str(self._get_kiro_root() / filename)
