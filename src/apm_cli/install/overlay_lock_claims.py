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
    """The *paths* the team lock claims, by the file or a folder above it, in any case."""
    from apm_cli.utils.paths import spelling_key

    keys = {spelling_key(claim.strip("/")) for claim in lock_claims(project_root)} - {""}
    return frozenset(
        path
        for path in paths
        if keys.intersection(
            spelling_key(path.rsplit("/", up)[0]) for up in range(path.count("/") + 1)
        )
    )
