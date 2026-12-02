"""MCP adapter for registry targets whose config is a Kiro-shaped ``mcpServers`` file.

Every path, name and label comes from the target registry
(``TargetProfile.mcp_json`` and the target's roots); the factory binds one
subclass per declaring target. Value encoding is the shared
:mod:`.mcp_json_values` owner, applied by the Kiro writer.
"""

from __future__ import annotations

import functools
from pathlib import Path

from ...integration.targets import KNOWN_TARGETS, resolve_user_root
from ...mcp_transport import TRANSPORT_SSE, TRANSPORT_STREAMABLE_HTTP
from ._remote_shapes import UNSUPPORTED, RemoteShape
from .kiro import KiroClientAdapter


class PiClientAdapter(KiroClientAdapter):
    """Writes ``<scope root>/<config_file>``; SSE remotes are refused."""

    @classmethod
    @functools.cache
    def for_target(cls, name: str) -> type:
        """Bind this adapter to registry target *name*."""
        spec = KNOWN_TARGETS[name].mcp_json
        shape = RemoteShape(
            runtime=name,
            label=spec.label,
            url_keys={TRANSPORT_STREAMABLE_HTTP: "url", TRANSPORT_SSE: UNSUPPORTED},
            evidence_url=spec.evidence_url,
        )
        attrs = {"target_name": name, "_client_label": spec.label, "mcp_json_spec": spec}
        attrs["__module__"] = cls.__module__
        return type(cls.__name__, (cls,), {**attrs, "remote_shape": shape})

    def _get_kiro_root(self) -> Path:
        if self.user_scope:
            return resolve_user_root(self.target_name)
        return self.project_root / KNOWN_TARGETS[self.target_name].root_dir

    def get_config_path(self) -> str:
        return str(self._get_kiro_root() / self.mcp_json_spec.config_file)
