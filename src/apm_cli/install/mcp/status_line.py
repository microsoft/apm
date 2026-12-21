"""The MCP install panel's closing status line: which servers it speaks for.

A server every target runtime loads from its plugin (an admitted native plugin)
or keeps out with its parked plugin is never written by APM, so the panel claims
nothing about it: no "All servers up to date" for a server APM did not write
(#7433). Every other summary keeps its wording.
"""

from __future__ import annotations

import builtins
from typing import Any

from apm_cli.install import verdict_record
from apm_cli.install.mcp.native_runtimes import loaded_from_plugin
from apm_cli.utils.console import STATUS_SYMBOLS


def apm_written_servers(mcp_deps: list, dep_runtimes: dict[int, Any]) -> int:
    """How many of *mcp_deps* APM writes or checks on at least one runtime.

    A self-defined server every resolved runtime loads from its plugin is not
    one of them (the writer's own ``loaded_from_plugin`` decision); a registry
    server and a server with no resolved runtime (scoped out) still count.
    """
    return sum(
        1
        for dep in mcp_deps
        if not (runtimes := set(dep_runtimes.get(id(dep)) or ()))
        or not loaded_from_plugin(dep, runtimes)
    )


def print_mcp_summary(
    console: Any,
    configured_count: int,
    successful_updates: builtins.set,
    skipped_count: int = 0,
    *,
    written_servers: int = 1,
) -> None:
    """Print the MCP install summary footer panel."""
    if not console:
        return
    skipped = f"skipped {skipped_count} server{'s' if skipped_count != 1 else ''}"
    if skipped_count and configured_count <= 0:
        verdict_record.unknown("mcp skipped servers")
        console.print(f"[yellow]{STATUS_SYMBOLS['warning']} {skipped.capitalize()}[/yellow]")
        return
    if configured_count > 0:
        verdict_record.unknown("mcp configured servers")  # a write is never a no-op
        # Use successful_updates (not servers_to_update) for accurate counts.
        # servers_to_update = all drift-detected servers (some may have failed).
        # successful_updates = servers that were re-applied AND succeeded.
        update_count = builtins.len(successful_updates)
        new_count = configured_count - update_count
        parts = []
        if new_count > 0:
            parts.append(f"configured {new_count} server{'s' if new_count != 1 else ''}")
        if update_count > 0:
            parts.append(f"updated {update_count} server{'s' if update_count != 1 else ''}")
        if skipped_count:
            parts.append(skipped)
        console.print(f"[green]{STATUS_SYMBOLS['success']} {', '.join(parts).capitalize()}[/green]")
    elif written_servers:
        console.print(f"[green]{STATUS_SYMBOLS['success']} All servers up to date[/green]")
