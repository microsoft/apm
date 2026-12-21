"""What a frozen install may persist to its deployment receipt (#7537).

``apm install --frozen`` writes no lockfile. Its receipt writes are held to the
same rule: it persists only records for files it physically created or
changed, and never re-keys, re-binds or retires an existing record. A frozen
run that changed no deployed file therefore leaves the receipt byte-identical.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any


def frozen_receipt_rows(
    session: Any,
    records: Mapping[str, Any],
    destinations: Mapping[str, str],
    bindings: Mapping[str, list[str]],
) -> tuple | None:
    """The receipt rows a frozen run persists; ``None`` outside a frozen run.

    Returns ``()`` when the run changed no file the receipt records, else
    ``(records, destinations, bindings, history)``: the receipt as it was
    loaded plus each record whose physical file is new or holds new bytes.
    """
    # The frozen chokepoint (InstallService.frozen_writes) withholds lockfile
    # writes through this context; the receipt follows the same switch.
    from apm_cli.deps.lockfile import _suppressed_writes

    if _suppressed_writes.get() is None:
        return None
    old_records, old_destinations, old_bindings, history = _on_disk(session)
    by_destination = {path: key for key, path in old_destinations.items()}
    resolved: dict[str, str] | None = None  # built only for a destination spelled anew
    kept_records, kept_destinations = dict(old_records), dict(old_destinations)
    kept_bindings = dict(old_bindings)
    changed = False
    for key, record in records.items():
        physical = destinations.get(key)
        previous = by_destination.get(physical) if physical is not None else None
        if previous is None and physical is not None:
            # A destination recorded before a folder became a link names the same file.
            if resolved is None:
                resolved = {os.path.realpath(path): k for k, path in old_destinations.items()}
            previous = resolved.get(os.path.realpath(physical))
        if previous is not None and old_records[previous].content_hash == record.content_hash:
            continue  # the same bytes under another key or binding: never persisted
        if previous is not None:
            for table in (kept_records, kept_destinations, kept_bindings):
                table.pop(previous, None)
        kept_records[key], kept_destinations[key] = record, destinations[key]
        kept_bindings[key] = bindings[key]
        changed = True
    if not changed:
        return ()
    kept_history = {key: value for key, value in history.items() if key in kept_records}
    return kept_records, kept_destinations, kept_bindings, kept_history


def _on_disk(session: Any) -> tuple[dict, dict, dict, dict]:
    """The receipt as the file holds it (read once, only when a frozen run persists)."""
    import json

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.receipt_history import canonical_bindings

    if not session.state_path.exists():
        return {}, {}, {}, {}
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    records = dict(DeploymentLedgerCodec.from_rows(data["records"]).records)
    bindings = canonical_bindings(data["bindings"])
    return records, dict(data["destinations"]), dict(bindings), dict(data.get("history", {}))
