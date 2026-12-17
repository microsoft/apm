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
    pins: dict[Path, tuple] = {}
    for path in (p for p in files if not p.is_symlink() and not _linked_parent(p)):
        if path.exists() and not path.is_file():
            continue  # a FIFO or folder there is never ours to restore or remove
        if (pin := _folder_chain(path)) is None:
            continue
        data = path.read_bytes() if path.is_file() else None  # sealed-source-exempt: own state
        before[path], pins[path] = data, pin
    try:
        yield
    except BaseException:
        for path, data in before.items():
            if _linked_parent(path) or not _chain_holds(pins[path]):
                _name_refused(path)  # a folder swapped since the snapshot: never written through
                continue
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


def _folder_chain(path: Path) -> tuple | None:
    """Each existing folder above *path*, as ``lstat`` sees it (links never followed):
    (folder, dev, ino, kind). A ``.git`` swapped for a link after the snapshot changes it;
    a folder the work creates later (``.git/apm``) is below the chain, never in it."""
    chain = []
    for folder in (path.parent, *path.parent.parents):
        try:
            status = os.lstat(folder)
        except FileNotFoundError:
            if chain:
                return None
            continue
        except OSError:
            return None
        chain.append((folder, status.st_dev, status.st_ino, status.st_mode >> 12))
    return tuple(chain)


def _chain_holds(pin: tuple) -> bool:
    for folder, dev, ino, kind in pin:
        try:
            status = os.lstat(folder)
        except OSError:
            return False
        if (status.st_dev, status.st_ino, status.st_mode >> 12) != (dev, ino, kind):
            return False
    return True


def _name_refused(path: Path) -> None:
    from apm_cli.utils.console import _rich_warning

    _rich_warning(
        f"Not restoring {path}: a folder above it changed since APM read it, "
        "so it is never written through.",
        symbol="warning",
    )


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
