"""Antigravity CLI (agy) implementation of MCP client adapter.

Antigravity CLI is Google's Gemini-derived agentic CLI.  Unlike Gemini
CLI (which stores MCP servers in ``settings.json``), Antigravity reads a
dedicated ``mcp_config.json`` with an ``mcpServers`` key -- the same JSON
schema, a different file:

.. code-block:: json

   {
     "mcpServers": {
       "server-name": {
         "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-foo"],
         "env": { "KEY": "value" }
       }
     }
   }

Scope resolution: project scope writes to
``<project_root>/.agents/mcp_config.json`` (opt-in -- the directory must
already exist).  User scope writes to ``~/.gemini/config/mcp_config.json``
unconditionally, creating the directory if needed.

Ref: https://antigravity.google/docs/mcp
"""

from pathlib import Path

from ._remote_shapes import remote_shape_row
from .base import _MCPLauncherArgumentGroup
from .gemini import GeminiClientAdapter


class AntigravityClientAdapter(GeminiClientAdapter):
    """Antigravity CLI MCP client adapter.

    Reuses GeminiClientAdapter's ``_format_server_config`` and
    ``configure_mcp_server`` (identical ``mcpServers`` JSON schema) and
    overrides only the config directory, the config filename, and the
    display name.  Antigravity writes MCP servers to a dedicated
    ``mcp_config.json`` rather than ``settings.json``.
    """

    remote_shape = remote_shape_row("antigravity")

    supports_user_scope: bool = True
    target_name: str = "antigravity"

    def _npm_argument_groups(self, arguments, resolved_env, runtime_vars, package_name):
        """Each registry argument rendered as before (#5938): Antigravity expands no
        references, so a variable keeps its resolved value; the shared launcher owner
        only decides where the package operand goes."""
        groups = []
        for entry in arguments or ():
            values = tuple(self._process_arguments([entry], resolved_env, runtime_vars))
            if not values:
                continue
            kind = entry.get("type", "") if isinstance(entry, dict) else ""
            kind = kind if kind in ("named", "positional") else "legacy"
            groups.append(_MCPLauncherArgumentGroup(kind, values))
        return groups

    def _get_config_dir(self) -> Path:
        """Return the ``.agents`` or ``~/.gemini/config`` directory."""
        if self.user_scope:
            return Path.home() / ".gemini" / "config"
        return self.project_root / ".agents"

    def get_config_path(self):
        """Return the path to ``mcp_config.json`` for the active scope."""
        return str(self._get_config_dir() / "mcp_config.json")
