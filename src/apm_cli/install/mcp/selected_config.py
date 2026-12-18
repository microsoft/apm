"""Which MCP config each runtime selects now, and the write records that name it.

A write record proves something about a config only when that config is the one
the runtime selects now: not another profile's (``HERMES_HOME``,
``XDG_CONFIG_HOME`` or ``LOCALAPPDATA`` switched since, #4864), and judged by
path identity when containment refuses the lookup itself (a looping config
folder, #6472). The records stay in :mod:`apm_cli.install.mcp.write_receipts`,
which owns the evidence and imports this side lazily (the install verb's import
budget); :func:`names_selected` is its selected-config side.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.mcp.write_receipts import McpWrite, McpWriteReceipts


def _unchecked_config(store: McpWriteReceipts, runtime: str) -> str | None:
    """The selected config's path as named, for identity only, when the adapter has it."""
    client = store._client(runtime)
    unchecked = getattr(client, "unchecked_config_path", None)
    path = unchecked() if unchecked is not None else None
    return store._spelled(Path(path).absolute().as_posix()) if path else None


def names_selected(store: McpWriteReceipts, write: McpWrite) -> bool:
    """Whether *write* names the config its runtime selects now, not another profile's.

    When containment refuses the lookup (the selected folder loops, #6472), path
    identity decides: the selected profile's record stays selected, its presence
    unknown (kept and reported, never removed), and another profile's never is.
    """
    from apm_cli.utils.path_security import PathTraversalError

    if write.config is None:
        return True
    try:
        return write.config == store._lookup_config(write.runtime)
    except PathTraversalError:
        return write.config == _unchecked_config(store, write.runtime)


def written_to_selected(
    store: McpWriteReceipts, *, adopted: bool = False
) -> dict[str, dict[str, str]]:
    """Servers *store* records written to the config each runtime selects now, by
    runtime, each with its recorded config path.

    A record without a config path, or naming another profile's config
    (``HERMES_HOME`` or ``XDG_CONFIG_HOME`` switched since), proves nothing
    about the selected file (#4864). A record whose selected config cannot be
    looked up (containment refuses a looping folder, #6472) stays only when it
    names that selected config by path: its config is unverifiable, which the
    caller reports, never a silent drop; another profile's record never stays.
    *adopted* adds the identical entries this project adopted there (#6408), for a
    warning only, never for removal.
    """
    written: dict[str, dict[str, str]] = {}
    records = (*store.writes.values(), *(store.adopted.values() if adopted else ()))
    for write in records:
        if write.config is not None and names_selected(store, write):
            written.setdefault(write.runtime, {})[write.name] = write.config
    return written
