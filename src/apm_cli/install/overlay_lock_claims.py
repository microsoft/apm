"""Where the team lock meets this clone's personal receipt (#5955 (4), #6608 FK1wk).

The one reader of what apm.lock.yaml claims (moved from ``overlay_state``, which
re-exports it). A pulled lock can claim a path a personal copy holds; the lock wins.
A caller about to delete reads it strictly: an unreadable lock is unknown, never
"no claims".
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


class LockUnreadableError(Exception):
    """apm.lock.yaml exists but cannot be read: which paths the team claims is unknown."""


def lock_locators(project_root: Path, *, strict: bool = False) -> tuple:
    """The locator of every deployment apm.lock.yaml records (path and harness).

    An absent lock claims nothing. An unreadable one claims nothing too, unless
    *strict* (a caller about to delete), which raises :class:`LockUnreadableError`.
    """
    import os

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    path = get_lockfile_path(project_root)
    try:
        lock = LockFile.read(path)
    except Exception as exc:
        if strict and os.path.lexists(path):
            raise LockUnreadableError(f"apm.lock.yaml cannot be read ({exc})") from exc
        return ()
    if lock is None:
        if strict and os.path.lexists(path):
            raise LockUnreadableError("apm.lock.yaml cannot be read")
        return ()
    ledger = DeploymentLedgerCodec.from_lockfile(lock)
    return tuple(record.locator for record in ledger.records.values())


def lock_owners(project_root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """The registry harnesses apm.lock.yaml's records name (aliases canonical), and the
    top-level roots of records that name none (an older lock's shared-root paths)."""
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.integration.targets import KNOWN_TARGETS

    locators = lock_locators(project_root)
    owners = {canonical_target_token(loc.target) for loc in locators} & set(KNOWN_TARGETS)
    legacy = {loc.value.split("/", 1)[0] for loc in locators if loc.target == UNATTRIBUTED_TARGET}
    return frozenset(owners), frozenset(legacy)


def lock_claims(project_root: Path, *, strict: bool = False) -> frozenset[str]:
    """Every path apm.lock.yaml records: the team's files, whichever harness wrote them."""
    return frozenset(locator.value for locator in lock_locators(project_root, strict=strict))


def lock_claimed(
    project_root: Path, paths: Iterable[str], *, strict: bool = False
) -> frozenset[str]:
    """The *paths* the team lock claims, by the file or a folder above it, in any case and
    any spelling of the same path (through :func:`apm_cli.utils.paths.claim_key`)."""
    from apm_cli.utils.paths import claim_key

    keys = {claim_key(claim) for claim in lock_claims(project_root, strict=strict)} - {""}

    def claimed(path: str) -> bool:
        key = claim_key(path)
        return bool(key) and any(key.rsplit("/", up)[0] in keys for up in range(key.count("/") + 1))

    return frozenset(path for path in paths if claimed(path))
