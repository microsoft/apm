"""Identical shared MCP entries a project install adopted, never wrote (#6408).

Project A writes an entry to a shared user-wide MCP config (a runtime with no
workspace config). Project B declares the same server, finds that identical
entry and writes nothing: B adopts it. B records the adoption on this machine
only, next to its MCP write evidence but never as a write, so it gives B no
authority to remove, retire or claim the entry. It only lets ``apm audit --ci``
warn when the entry B relies on goes missing. An adoption is dropped once its
entry is absent, or once B writes the entry itself.

The records stay in :mod:`apm_cli.install.mcp.write_receipts`, which owns the
evidence; this module is its lazily imported #6408 side. It also holds the
per-install context collector for runtimes where MCP reconciliation actually
wrote or verified a server (#7636).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.mcp.write_receipts import McpWrite, McpWriteReceipts

# (runtime, server name, requested info) of each identical entry the current install adopted.
Adoption = tuple[str, str, dict | None]
_adoptions: ContextVar[list[Adoption] | None] = ContextVar("apm_mcp_adoption_journal", default=None)
_reconciled_mcp_runtimes: ContextVar[set[str] | None] = ContextVar(
    "apm_reconciled_mcp_runtimes", default=None
)


@contextmanager
def capture_reconciled_mcp_runtimes() -> Iterator[set[str]]:
    """Collect the runtimes where MCP reconciliation actually configured or verified a server."""
    seen: set[str] = set()
    token = _reconciled_mcp_runtimes.set(seen)
    try:
        yield seen
    finally:
        _reconciled_mcp_runtimes.reset(token)


def record_reconciled_mcp_runtimes(runtimes: Iterable[str]) -> None:
    """Record *runtimes* when running inside :func:`capture_reconciled_mcp_runtimes`."""
    seen = _reconciled_mcp_runtimes.get()
    if seen is not None:
        seen.update(runtimes)


def note_mcp_adoption(runtime: str, name: str, requested_info: dict | None = None) -> None:
    """Record that the current install found *name*'s identical entry and wrote nothing.

    No-op outside a journal; only a shared user-wide config keeps the record.
    """
    adoptions = _adoptions.get()
    if adoptions is not None:
        adoptions.append((runtime, name, requested_info))


class adoption_journal:
    """Collect the adoptions noted until :meth:`close` (one install's MCP phase)."""

    def __init__(self) -> None:
        self.entries: list[Adoption] = []
        self._token = _adoptions.set(self.entries)

    def close(self) -> None:
        _adoptions.reset(self._token)


def adoption_row(adoption: McpWrite) -> dict[str, Any]:
    """An adopted entry's record: where it is, never a fingerprint of APM's write."""
    return {
        "runtime": adoption.runtime,
        "name": adoption.name,
        "config": adoption.config,
        "key": adoption.key,
    }


def load_adopted(store: McpWriteReceipts, data: Any) -> None:
    """Take evidence *data*'s adoptions, in the root spelling the writes use."""
    from apm_cli.install.mcp.write_receipts import _ident, _parse_writes

    for adoption in _parse_writes(data, "adopted"):
        adoption = replace(adoption, config=store._spelled(adoption.config))
        store.adopted[_ident(adoption)] = adoption


def dump_adopted(store: McpWriteReceipts, data: dict[str, Any]) -> None:
    """Add the adoptions to evidence *data*; none leaves the file as before #6408."""
    if store.adopted:
        data["adopted"] = [adoption_row(store.adopted[i]) for i in sorted(store.adopted)]


def adopt(store: McpWriteReceipts, adoptions: Iterable[Adoption]) -> None:
    """Record identical entries this install found in a shared user-wide config.

    Only a located entry in a config outside the project root counts, and
    never one this project's records prove it wrote. A record whose entry now
    holds another value is stale: the identical entry is adopted instead.
    """
    from apm_cli.install.mcp.ownership import _native_config_key
    from apm_cli.install.mcp.write_receipts import McpWrite, _ident

    for runtime, name, requested_info in adoptions:
        client = store._client(runtime)
        config = store._config(runtime)
        if store.user_scope or client is None or config is None or _inside(store, config):
            continue
        key = _native_config_key(client, name, requested_info=requested_info)
        adoption = McpWrite(runtime, name, config, key, None)
        recorded = store.writes.get(_ident(adoption))
        stale = (
            recorded is not None
            and recorded.usable
            and not store._proves(runtime, recorded.key, recorded.content_hash)
        )
        if key not in (store._existing(runtime) or {}) or (recorded and not stale):
            continue
        if stale:
            store.forget(recorded)
        if store.adopted.get(_ident(adoption)) != adoption:
            store.adopted[_ident(adoption)] = adoption
            store._dirty = True


def _inside(store: McpWriteReceipts, config: str) -> bool:
    try:
        return Path(config).resolve().is_relative_to(store.project_root.resolve())
    except (OSError, RuntimeError):  # a symlink loop raises RuntimeError before 3.13
        return True
