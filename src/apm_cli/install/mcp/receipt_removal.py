"""The one place an MCP write receipt removes a native entry (#4737, #4864, #4792).

A receipt removes the entry it names only by that exact native key, only in
the selected config, and only once the removal owner
(:func:`apm_cli.install.mcp.removal_proof.proves_recorded_mcp_write`) proves
it is still the bytes APM recorded writing there.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.mcp.write_receipts import McpWrite, McpWriteReceipts

_log = logging.getLogger(__name__)


class McpReceiptRemoval:
    """The :class:`~apm_cli.install.mcp.write_receipts.McpWriteReceipts` exact-key remover."""

    def _remove_entry(self: McpWriteReceipts, write: McpWrite, logger: Any) -> bool:
        """Remove *write*'s selected-config entry once the removal owner proves it; whether gone."""
        from apm_cli.install.errors import RequiredIntegrationError
        from apm_cli.install.mcp.removal_proof import proves_recorded_mcp_write
        from apm_cli.integration.mcp_integrator_install import _remove_native_entry

        client = self._client(write.runtime)
        existing = self._existing(write.runtime)
        if not (
            write.usable
            and write.config == self._config(write.runtime)
            and proves_recorded_mcp_write(client, existing, write.key, write.content_hash)
        ):
            return False
        try:
            _remove_native_entry(client, write.key, logger)
        except RequiredIntegrationError:
            # A config the exact-key remover cannot rewrite keeps the entry.
            _log.debug("Could not remove MCP entry %s", write.key, exc_info=True)
        self._entries.clear()
        if self._presence(write) is False:
            self.forget(write)
            return True
        return False
