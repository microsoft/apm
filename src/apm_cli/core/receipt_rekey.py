"""The deployment-receipt session's re-key of re-spelled receipt records (#7537).

Methods of the receipt session (the receipt's single owner, core/deployment_ledger.py): when the install drops a
claim as the old spelling of a current claim, the receipt record moves to the
current claim, so the receipt carries one spelling per file, as the lock does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path


class ReceiptRekey:
    """Re-key receipt records whose claim was re-spelled."""

    def rekey_respelled_claims(self, lockfile) -> None:
        """After the lock commits: move each receipt record whose claim the install
        dropped as an old spelling to the current claim (no I/O when none is)."""
        from apm_cli.core.claim_place import respelling_map
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
        from apm_cli.core.scope import InstallScope, get_apm_home

        if lockfile is None:
            return
        value = DeploymentLedgerCodec.legacy_value
        claimed = {value(r.locator) for r in DeploymentLedgerCodec.from_lockfile(lockfile).records.values()}  # fmt: skip
        unclaimed = {value(r.locator) for r in self._records.values()} - claimed
        if not unclaimed:
            return
        from apm_cli.integration.targets import resolve_audit_targets

        user_scope = self.scope is InstallScope.USER
        manifest_root = get_apm_home() if user_scope else Path(self.root)
        targets = resolve_audit_targets(manifest_root, user_scope=user_scope, lockfile=lockfile)
        moves = respelling_map(unclaimed, claimed, targets, Path(self.root), user_scope)
        if moves:
            type(self)(self.root, self.scope, lockfile).rekey_respelled(moves, targets)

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
