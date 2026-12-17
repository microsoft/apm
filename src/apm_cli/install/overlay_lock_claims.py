"""Where the team lock meets this clone's personal receipt (#5955 (4), #6608 FK1wk).

A pulled lock can claim a path a personal copy holds. The lock wins: ``apm list``
lists the path once, as the team's. The lock is read only through its owner,
:mod:`apm_cli.install.overlay_state`.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state import lock_claims


def lock_claimed(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """The *paths* the team lock claims, by the file or a folder above it, in any case and
    any spelling of the same path (through :func:`apm_cli.utils.paths.claim_key`)."""
    from apm_cli.utils.paths import claim_key

    keys = {claim_key(claim) for claim in lock_claims(project_root)} - {""}

    def claimed(path: str) -> bool:
        key = claim_key(path)
        return bool(key) and any(key.rsplit("/", up)[0] in keys for up in range(key.count("/") + 1))

    return frozenset(path for path in paths if claimed(path))
