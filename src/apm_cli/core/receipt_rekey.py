"""DeploymentMaterializationSession's re-key of re-spelled receipt records (#7537).

A mixin of the session (the receipt's single owner): when the install drops a
claim as the old spelling of a current claim, the receipt record moves to the
current claim, so the receipt carries one spelling per file, as the lock does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path


class ReceiptRekey:
    """Re-key receipt records whose claim was re-spelled."""

    def claimed_values(self) -> frozenset[str]:
        """The values the session's lockfile claims."""
        return frozenset(self._claims)

    def unclaimed_receipt_values(self) -> frozenset[str]:
        """The values of receipt records no current claim names."""
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

        values = (DeploymentLedgerCodec.legacy_value(r.locator) for r in self._records.values())
        return frozenset(value for value in values if value not in self._claims)

    def rekey_respelled(self, moves: Mapping[str, str], targets: Sequence) -> None:
        """Move each receipt record of an old value to its new value, when the file
        at the new value still holds the recorded bytes; persist once."""
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
        from apm_cli.utils.content_hash import compute_file_hash

        keys = {DeploymentLedgerCodec.legacy_value(r.locator): k for k, r in self._records.items()}
        moved = False
        for old, new in moves.items():
            key = keys.get(old)
            if key is None:
                continue
            record = self._records[key]
            path = Path(self.root) / new
            if not path.is_file() or compute_file_hash(path) != record.content_hash:
                continue
            for table in (self._records, self._destinations, self._bindings):
                table.pop(key, None)
            self._physical_keys = {v: k for k, v in self._destinations.items()}
            self.record(
                {path: record.content_hash}, targets, record.active_owner, evidence_only=True
            )
            moved = True
        if moved:
            self.flush()
