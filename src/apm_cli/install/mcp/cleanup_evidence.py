"""MCP write evidence after a cleanup removed or kept entries (#4737, #4792).

The records stay in :mod:`apm_cli.install.mcp.write_receipts`, which owns the
evidence; this module is its lazily imported cleanup side: a record never
outlives its entry, and an entry a cleanup kept as the user's is no longer
tracked. Both are best effort.
"""

from __future__ import annotations

import logging
from pathlib import Path

_log = logging.getLogger("apm_cli.install.mcp.write_receipts")


def forget_removed_mcp_writes(project_root: Path, *, user_scope: bool) -> None:
    """After a cleanup, drop the records of entries no longer present (best effort).

    A record must never outlive its entry: a later identical entry is the user's.
    """
    from apm_cli.install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(  # sealed-source-exempt: MCP write evidence
            project_root, user_scope=user_scope
        )
        store.forget_absent()
        store.save()
    except (OSError, ValueError):
        _log.debug("MCP write evidence left unchanged after cleanup", exc_info=True)


def forget_mcp_writes(
    project_root: Path, *, user_scope: bool, dropped: dict[str, set[str]]
) -> None:
    """Drop the records of entries a cleanup kept as the user's (#4792 ruling A), best effort.

    *dropped* maps a runtime to the servers kept in its selected config, so no
    later receipt-proven retirement acts on an entry APM stopped tracking.
    """
    from apm_cli.install.mcp.write_receipts import McpWriteReceipts

    try:
        store = McpWriteReceipts.open(  # sealed-source-exempt: MCP write evidence
            project_root, user_scope=user_scope
        )
        for write in list(store.writes.values()):
            if write.name in dropped.get(write.runtime, ()) and store._selected(write):
                store.forget(write)
        store.save()
    except (OSError, ValueError):
        _log.debug("MCP write evidence left unchanged after a kept cleanup", exc_info=True)
