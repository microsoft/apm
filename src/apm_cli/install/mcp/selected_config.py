"""Which MCP config each runtime selects now, and the write records that name it.

A write record proves something about a config only when that config is the one
the runtime selects now: not another profile's (``HERMES_HOME``,
``XDG_CONFIG_HOME`` or ``LOCALAPPDATA`` switched since, #4864), and judged by
path identity when containment refuses the lookup itself (a looping config
folder, #6472). The records stay in :mod:`apm_cli.install.mcp.write_receipts`,
which owns the evidence; :class:`SelectedMcpConfig` is its selected-config side.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.mcp.write_receipts import McpWrite


class SelectedMcpConfig:
    """The selected-config lookups of :class:`~apm_cli.install.mcp.write_receipts.McpWriteReceipts`."""

    def _config(self, runtime: str) -> str | None:
        """The config *runtime* selects now; None when there is none to look up.

        A lookup containment refuses (a looping config folder, #6472) selects no
        config, so no record is judged against it and no command stops on it.
        """
        from apm_cli.utils.path_security import PathTraversalError

        try:
            return self._lookup_config(runtime)
        except PathTraversalError:
            return None

    def _unchecked_config(self, runtime: str) -> str | None:
        """The selected config's path as named, for identity only, when the adapter has it."""
        client = self._client(runtime)
        unchecked = getattr(client, "unchecked_config_path", None)
        path = unchecked() if unchecked is not None else None
        return self._spelled(Path(path).absolute().as_posix()) if path else None

    def _lookup_config(self, runtime: str) -> str | None:
        client = self._client(runtime)
        path = client.peek_config_path() if client is not None else None  # never mkdirs
        return self._spelled(Path(path).absolute().as_posix()) if path else None

    def _selected(self, write: McpWrite) -> bool:
        """Whether *write* names the config this install selects (not another profile's)."""
        return write.config is None or write.config == self._config(write.runtime)

    def written_to_selected(self) -> dict[str, dict[str, str]]:
        """Servers recorded written to the config each runtime selects now, by runtime,
        each with its recorded config path.

        A record without a config path, or naming another profile's config
        (``HERMES_HOME`` or ``XDG_CONFIG_HOME`` switched since), proves nothing
        about the selected file (#4864). A record whose selected config cannot be
        looked up (containment refuses a looping folder, #6472) stays only when it
        names that selected config by path: its config is unverifiable, which the
        caller reports, never a silent drop; another profile's record never stays.
        """
        from apm_cli.utils.path_security import PathTraversalError

        written: dict[str, dict[str, str]] = {}
        for write in self.writes.values():
            if write.config is None:
                continue
            try:
                selected = write.config == self._lookup_config(write.runtime)
            except PathTraversalError:
                selected = write.config == self._unchecked_config(write.runtime)
            if selected:
                written.setdefault(write.runtime, {})[write.name] = write.config
        return written
