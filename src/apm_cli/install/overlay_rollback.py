"""Rollback of this checkout's personal state (#6608 FSN2O, #6836 FWc5e).

Owner: install/overlay_state.personal_state_restored delegates here. A failed
promotion or targets edit puts the overlay state file and the exclude file back
byte for byte, never through a link: the restore goes through an unpredictable,
exclusively created sibling, and a file whose folder is a link is left alone.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path


@contextmanager
def personal_state_restored(project_root: Path) -> Iterator[None]:
    """This checkout's personal state (its overlay state file and exclude file) restored
    byte-for-byte when the work inside fails, so a half-applied promotion never lands
    alone (#6608 FSN2O). A linked file is never written through: it was refused."""
    from apm_cli.install.overlay_state import (
        OverlayStateUnreadable,
        exclude_target,
        state_path,
    )

    located = exclude_target(project_root)
    try:
        state = state_path(project_root)
    except OverlayStateUnreadable:  # a linked record is refused, never restored through
        state = None
    files = [p for p in (state, located and located[0]) if p]
    before: dict[Path, bytes | None] = {}
    for path in (p for p in files if not p.is_symlink() and not _linked_parent(p)):
        if path.exists() and not path.is_file():
            continue  # a FIFO or folder there is never ours to restore or remove
        data = path.read_bytes() if path.is_file() else None  # sealed-source-exempt: own state
        before[path] = data
    try:
        yield
    except BaseException:
        for path, data in before.items():
            if _linked_parent(path):
                continue  # linked since the snapshot: never written through
            if data is None:
                path.unlink(missing_ok=True)
                continue
            _restore(path, data)
        raise


def _linked_parent(path: Path) -> bool:
    """Whether *path*'s folder is a link (or cannot be examined): never written into."""
    from apm_cli.utils.path_security import is_link_stat

    try:
        return is_link_stat(os.lstat(path.parent))
    except OSError:
        return True


def _restore(path: Path, data: bytes) -> None:
    """Put *data* at *path* through an unpredictable, exclusively created sibling
    (mkstemp: O_CREAT|O_EXCL, never an existing name or link), then replace (FWc5e)."""
    import tempfile

    handle, staged = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".restore", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(staged, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(staged)
        raise
