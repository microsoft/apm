"""The removal proof every MCP native-entry removal reads (#4792).

Split from :mod:`apm_cli.install.mcp.ownership`, which keeps the baseline
comparator and the refusing wrapper ``require_removable_mcp_connections``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def mcp_removal_conflicts(
    client: Any,
    names: set[str],
    stored_configs: dict[str, dict],
    native_hashes: dict[str, str] | None = None,
    *,
    text: str | None = None,
) -> list[str]:
    """The *names* whose native entry does not prove APM's unchanged content (sorted).

    The one ownership check every MCP removal reads (#4792). Masked adapters are
    compared in masked space through the recorded fingerprint. Callers that keep
    and report instead of refusing read this directly; removal paths that refuse
    use :func:`require_removable_mcp_connections`. *text* is the config a
    cleaner already read: the check reads the same bytes it will rewrite,
    so proof costs no extra I/O.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.install.mcp.ownership import (
        NativeMcpConnectionState,
        compare_native_mcp_connection,
    )

    if not names:
        existing: dict = {}
    elif text is None:
        existing = MCPConflictDetector(client).get_existing_server_configs()
    else:
        from apm_cli.integration.user_config_reader import config_view_from_text

        view = config_view_from_text(client, text, Path(client.peek_config_path()))
        existing = MCPConflictDetector(client).server_table(view) or {}
    return [
        name
        for name in sorted(names)
        if compare_native_mcp_connection(
            client,
            name,
            requested_info=None,
            stored_config=stored_configs.get(name),
            managed=True,
            existing_configs=existing,
            native_hash=(native_hashes or {}).get(name),
            removal=True,
        )
        is NativeMcpConnectionState.CONFLICT
    ]
