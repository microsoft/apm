"""A clone's personal files, claimed from its overlay receipt (#6608).

A personal harness's deployment records live in the per-clone overlay receipt
(``install/overlay_state.py``, in this clone's git dir), not in
``apm.lock.yaml``, so the lock never claims them and the session's
:meth:`baseline` would refuse APM's own personal copy as unmanaged. The overlay
receipt is APM's record of those writes. A path's own installation receipt is
claimed for this run only when the lock does not claim it (a lock claim always
wins), its active owner and content hash are exactly the overlay entry's, and
the file still holds those bytes: an edited file stays the user's. A frozen
replay claims nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def adopt_personal_receipts(
    session: Any, claims: Mapping[str, tuple[str, str]], targets: Sequence[Any]
) -> frozenset[str]:
    """Claim *claims* (project-relative path -> (owner, ``sha256:`` digest)); return the
    lock values claimed, with their skill folders. They rebind to the committed claims
    after the lockfile commits."""
    from apm_cli.install.deployed_paths import deployed_path_entry, skill_dir_entry

    if session is None or not claims or session.verify_only:
        return frozenset()
    adopted: set[str] = set()
    for key, record in session._records.items():
        physical = session._destinations.get(key)
        if physical is None:
            continue
        try:
            value = deployed_path_entry(Path(physical), session.root, targets)
        except (RuntimeError, ValueError):
            continue
        claim = claims.get(value)
        if claim is None or session._claims.get(value):
            continue
        owner, content_hash = claim
        if record.active_owner != owner or record.content_hash != content_hash:
            continue
        if session._holds(Path(physical), record):
            session._claims[value] = [record]
            session._bindings[key] = [owner, session._claim_signature(value)]
            session._migrated[key], session._dirty = value, True
            skill_dir = skill_dir_entry(
                Path(physical), session.root, record.locator.target, targets
            )
            adopted.update((value, *skill_dir))
    return frozenset(adopted)
