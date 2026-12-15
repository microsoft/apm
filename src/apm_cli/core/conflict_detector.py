"""MCP server conflict detection and resolution."""

from collections.abc import Mapping
from typing import Any

from ..adapters.client.base import MCPClientAdapter


def object_server_table(config: Any, key: str) -> dict[str, Any] | None:
    """A copy of *config*'s MCP server table; None when that table is not an object.

    The one "object server table" rule (#5653): a missing or null table holds
    no servers, and a list (for example ``[[name, entry]]``) is never coerced
    into entries -- it proves, removes and names nothing.
    """
    table = config.get(key) if isinstance(config, Mapping) else None
    if table is None:
        return {}
    return dict(table) if isinstance(table, Mapping) else None


class MCPConflictDetector:
    """Handles detection and resolution of MCP server configuration conflicts."""

    def __init__(self, runtime_adapter: MCPClientAdapter):
        """Initialize the conflict detector.

        Args:
            runtime_adapter: The MCP client adapter for the target runtime.
        """
        self.adapter = runtime_adapter

    def check_server_exists(
        self, server_reference: str, server_info: dict[str, Any] | None = None
    ) -> bool:
        """Check if a server already exists in the configuration.

        Args:
            server_reference: Server reference to check (e.g., 'github', 'io.github.github/github-mcp-server').
            server_info: Registry entry already resolved by the caller. When
                given, it is used instead of querying the adapter's registry,
                which may differ from a per-dependency custom registry.

        Returns:
            True if server already exists, False otherwise.
        """
        existing_servers = self.get_existing_server_configs()

        # Try to get server info from registry for UUID comparison
        try:
            if server_info is None:
                server_info = self.adapter.registry_client.find_server_by_reference(
                    server_reference
                )
            if server_info and server_info.get("id"):
                server_uuid = server_info["id"]

                # Check if any existing server has the same UUID
                for existing_name, existing_config in existing_servers.items():  # noqa: B007
                    if isinstance(existing_config, dict):
                        existing_id = existing_config.get("id")
                        if self.adapter.target_name == "codex":
                            from ..adapters.client.codex import CodexClientAdapter

                            existing_id = CodexClientAdapter.get_registry_id(existing_config)
                        if existing_id == server_uuid:
                            return True
            elif server_info:
                # MCP Registry v0.1 entries carry no stable id; match by name
                # without further registry lookups.
                names = {server_reference}
                if isinstance(server_info.get("x-github"), dict):
                    names.add(server_info["x-github"].get("name"))
                names.add(server_info.get("name"))
                return any(name in existing_servers for name in names if isinstance(name, str))
        except Exception:
            # If registry lookup fails, fall back to canonical name comparison
            canonical_name = self.get_canonical_server_name(server_reference)

            # Check for exact canonical name match
            if canonical_name in existing_servers:
                return True

            # Check if any existing server resolves to the same canonical name
            for existing_name in existing_servers.keys():  # noqa: SIM118
                if existing_name != canonical_name:  # Avoid duplicate checking
                    try:
                        existing_canonical = self.get_canonical_server_name(existing_name)
                        if existing_canonical == canonical_name:
                            return True
                    except Exception:  # noqa: S112
                        # If we can't resolve an existing server name, skip it
                        continue

        return False

    def get_canonical_server_name(self, server_ref: str) -> str:
        """Get canonical server name from MCP Registry.

        Args:
            server_ref: Server reference to resolve.

        Returns:
            Canonical server name if found in registry, otherwise the original reference.
        """
        try:
            # Use existing registry client that's already initialized in adapters
            server_info = self.adapter.registry_client.find_server_by_reference(server_ref)

            if server_info:
                # Use the server name from x-github.name field, or fallback to server.name
                if "x-github" in server_info and "name" in server_info["x-github"]:
                    return server_info["x-github"]["name"]
                elif "name" in server_info:
                    return server_info["name"]
        except Exception:
            # Graceful fallback on registry failure
            pass

        # Fallback: return the reference as-is if not found in registry
        return server_ref

    def server_table(self, config: Any = None) -> dict[str, Any] | None:
        """The config's MCP server entries; None when its server table is not an object.

        *config* is the adapter's view of a document a caller already read
        (#4792); omitted, the adapter reads its own config.

        The one "object server table" rule (#5653): a list (for example
        ``[[name, entry]]``) would coerce into entries APM never wrote, so it
        proves nothing and names nothing. Codex carries an extra TOML-flat-key
        fallback because its config can spell entries as ``mcp_servers.<name>``
        at the top level instead of nested under a ``mcp_servers`` table.
        """
        # None: the adapter refused an unparseable config and already named it (#5596).
        existing_config = (self.adapter.get_current_config() if config is None else config) or {}
        key = self.adapter.mcp_servers_key
        if not key:
            return {}
        servers = object_server_table(existing_config, key)
        if servers is None:
            return None

        if key == "mcp_servers":
            # Codex TOML quirk: handle ``mcp_servers."name"`` flat keys in
            # addition to the nested table.
            for raw_key, value in existing_config.items():
                if not raw_key.startswith("mcp_servers."):
                    continue
                server_name = raw_key[len("mcp_servers.") :]
                if server_name.startswith('"') and server_name.endswith('"'):
                    server_name = server_name[1:-1]
                if isinstance(value, dict) and (
                    "command" in value or "args" in value or "url" in value
                ):
                    servers[server_name] = value

        return servers

    def get_existing_server_configs(self) -> dict[str, Any]:
        """Extract all existing server configurations, keyed by server name.

        Reads the adapter's MCP servers using ``adapter.mcp_servers_key`` so
        every adapter class is handled uniformly; a server table that is not
        an object holds no servers (:meth:`server_table`).
        """
        return self.server_table() or {}

    def get_conflict_summary(self, server_reference: str) -> dict[str, Any]:
        """Get detailed information about a conflict.

        Args:
            server_reference: Server reference to analyze.

        Returns:
            Dictionary with conflict details.
        """
        canonical_name = self.get_canonical_server_name(server_reference)
        existing_servers = self.get_existing_server_configs()

        conflict_info = {
            "exists": False,
            "canonical_name": canonical_name,
            "conflicting_servers": [],
        }

        # Check for exact canonical name match
        if canonical_name in existing_servers:
            conflict_info["exists"] = True
            conflict_info["conflicting_servers"].append(
                {"name": canonical_name, "type": "exact_match"}
            )

        # Check if any existing server resolves to the same canonical name
        for existing_name in existing_servers.keys():  # noqa: SIM118
            if existing_name != canonical_name:  # Avoid duplicate reporting
                existing_canonical = self.get_canonical_server_name(existing_name)
                if existing_canonical == canonical_name:
                    conflict_info["exists"] = True
                    conflict_info["conflicting_servers"].append(
                        {
                            "name": existing_name,
                            "type": "canonical_match",
                            "resolves_to": existing_canonical,
                        }
                    )

        return conflict_info
