"""Devin CLI and Devin Desktop implementation of MCP client adapter.

Devin reads MCP configuration from ``.devin/mcp_config.json`` at project
scope and ``~/.config/devin/mcp_config.json`` (or
``$XDG_CONFIG_HOME/devin/mcp_config.json``) at user scope.  The schema uses
a ``mcpServers`` object supporting stdio (``command`` / ``args`` / ``env``)
and remote HTTP/SSE (``url`` / ``transport`` / ``headers``) servers.

Ref: https://docs.devin.ai/cli/extensibility/mcp/configuration
"""

from __future__ import annotations

import functools
from pathlib import Path

from ...integration.targets import KNOWN_TARGETS, resolve_user_root
from ...mcp_transport import TRANSPORT_SSE, TRANSPORT_STREAMABLE_HTTP
from ._remote_shapes import RemoteShape
from .kiro import KiroClientAdapter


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

    def _get_kiro_root(self) -> Path:
        if self.user_scope:
            return resolve_user_root(self.target_name)
        return self.project_root / KNOWN_TARGETS[self.target_name].root_dir

    def get_config_path(self) -> str:
        spec = getattr(self, "mcp_json_spec", None)
        filename = spec.config_file if spec is not None else "mcp_config.json"
        return str(self._get_kiro_root() / filename)
