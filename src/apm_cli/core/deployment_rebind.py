"""Rebind a receipt to the lock's claim when the lock re-owns bytes APM wrote (#5955, #6846).

Two routes reach one rule. A pulled lock can claim a path for another owner (a
package moved to another path) or, for a personal copy, for other bytes; the lock
wins. A receipt is rebound to the lock's claim, under the lock's owner, only while
the file still holds the receipted bytes, so the deploy trusts them as a baseline
and the commit persists the new owner. Anything else keeps today's refusal. A
re-key (#5418: one local package, its absolute legacy key now spelled portably) is
no move: the install carries those receipts with their history after commit.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from .deployment_ledger import DeploymentLedgerCodec


def rebind_to_lock(session: Any, key: str, value: str, record: Any, locked: list) -> bool:
    """Rebind receipt *record* to the lock's claim on *value* under the lock's owner, for
    this run and (through the migrated set) the committed receipt. ``False`` when the
    lock's owner is not one this lock installs."""
    owner = locked[0].active_owner
    if owner not in session._valid_owners:
        return False
    session._records[key] = dataclasses.replace(record, owners=(owner,), active_owner=owner)
    session._history.forget(key)  # the old owner's hashes never authorize a later write
    session._claims[value] = locked
    session._bindings[key] = [owner, session._claim_signature(value)]
    session._migrated[key], session._dirty = value, True
    return True


def _rekeyed(root: Path, old: str, new: str) -> bool:
    """Whether *new* is the portable key the #5418 re-key gives the absolute local *old*
    (under the same source root ``rekey_legacy_local_identities`` reads)."""
    from types import SimpleNamespace

    from apm_cli.deps.local_identity import legacy_local_renames

    if not old.startswith("local:"):
        return False
    row = SimpleNamespace(anchored_local_path=old.removeprefix("local:"))
    current = legacy_local_renames({old: row}, root).get(old)
    return current is not None and f"local:{current}" == new


def rebind_moved_owners(session: Any) -> None:
    """A package moved: the lock claims a receipted path for one other owner and records
    the receipt's own hash. While the file still holds exactly those bytes (receipt sha
    == lock hash == disk), the receipt follows the new owner; any mismatch, an edit
    included, keeps the refusal. A frozen replay verifies and rebinds nothing."""
    if session is None or session.verify_only:
        return
    from apm_cli.core.scope import get_source_root

    for key, record in list(session._records.items()):
        value = DeploymentLedgerCodec.legacy_value(record.locator)
        locked = session._claims.get(value) or []
        owners = {claim.active_owner for claim in locked}
        if len(owners) != 1 or record.active_owner in owners or record.content_hash is None:
            continue
        if _rekeyed(get_source_root(session.scope), record.active_owner, next(iter(owners))):
            continue  # a re-key, not a move: carried with its history after commit
        if any(claim.content_hash != record.content_hash for claim in locked):
            continue
        physical = session._destinations.get(key)
        if physical is not None and session._holds(Path(physical), record):
            rebind_to_lock(session, key, value, record, locked)
