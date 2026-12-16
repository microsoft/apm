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

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def adopt_personal_receipts(
    session: Any, claims: Mapping[str, tuple], targets: Sequence[Any]
) -> frozenset[str]:
    """Claim *claims* (project-relative path -> (owner, ``sha256:`` digest, stat token,
    verified_at)); return the lock values claimed, with their skill folders. They
    rebind to the committed claims after the lockfile commits.

    The bytes are proven without hashing when the file still shows the token the
    overlay recorded with its digest and that token had aged out of the racy window
    (:mod:`apm_cli.utils.stat_token`); otherwise the file is hashed once.
    """
    from apm_cli.install.deployed_paths import deployed_path_entry, skill_dir_entry

    if session is None or not claims or session.verify_only:
        return frozenset()
    adopted: set[str] = set()
    folders: dict[str, bool] = {}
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
        owner, content_hash, stamp, verified_at = claim
        if record.active_owner != owner or record.content_hash != content_hash:
            continue
        path = Path(physical)
        held = _token_holds(path, stamp, verified_at) or session._holds(path, record)
        if held:
            session._claims[value] = [record]
            session._bindings[key] = [owner, session._claim_signature(value)]
            session._migrated[key], session._dirty = value, True
            adopted.add(value)
        # A skill folder is APM's while each receipted member in it is unedited or gone
        # (a gone member is redeployed); one edited member keeps the folder the user's.
        for folder in skill_dir_entry(path, session.root, record.locator.target, targets):
            folders[folder] = folders.get(folder, True) and (held or not os.path.lexists(path))
    return frozenset(adopted | {folder for folder, apm in folders.items() if apm})


def _token_holds(path: Path, stamp: tuple[int, ...], verified_at: int) -> bool:
    """Whether *path* still shows the aged stat token its digest was recorded with."""
    from apm_cli.utils.stat_token import stamp_of, trusted

    if not trusted(stamp, verified_at):
        return False
    try:
        return stamp_of(os.lstat(path)) == tuple(stamp)
    except OSError:
        return False
