"""The project-local mark of an install whose journal is not settled yet (#6383).

An install writes its crash journals (the manifest record and the deploy store)
under APM home. Before it writes the first one, it creates this marker in the
workspace's ``apm_modules`` folder, durably. It removes the marker only once no
journal of that workspace is left. A reader stats the marker before it reads APM
home, so a clean project costs one stat and no APM-home path: ``apm list`` in CI
reads the project only (``list.ci_isolation``). A crash leaves the marker behind:
the reader then reads APM home, and the next install clears it.
"""

from __future__ import annotations

import contextlib
import errno
import os
from collections.abc import Callable
from pathlib import Path

MARKER = ".apm-install-unfinished"

# The ``apm_modules`` folders this process created for a marker: clear() removes such
# a folder again once it is empty, so a project that had none keeps none.
_CREATED: set[Path] = set()


def marker_path(workspace: Path) -> Path:
    """Where *workspace*'s marker lives; ``apm_modules`` is never tracked."""
    return Path(os.path.abspath(workspace)) / "apm_modules" / MARKER


def marked(workspace: Path) -> bool:
    """Whether an install of *workspace* may have left a journal: one stat."""
    return os.path.lexists(marker_path(workspace))


def mark(workspace: Path) -> None:
    """Create *workspace*'s marker before any journal of it reaches APM home.

    The folder entries are flushed before the journal write: the parent's entry for
    every folder this call creates (``apm_modules``), then the file, then its entry
    in ``apm_modules``. A crash therefore never keeps a journal and loses its marker,
    and a flush that fails stops the journal from being written. Cost: one directory
    flush more per folder created (the first install), plus one per marker.
    """
    path = marker_path(workspace)
    missing, folder = [], path.parent
    while not folder.exists():
        missing.append(folder)
        folder = folder.parent
    if missing:
        path.parent.mkdir(parents=True)
        _CREATED.add(path.parent)
        for created in reversed(missing):  # each new folder's entry in its parent
            _fsync_dir(created.parent)
    else:  # resolution may have made apm_modules earlier in this run, unflushed
        _fsync_dir(path.parent.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


def clear(workspace: Path, journals_left: Callable[[], bool]) -> None:
    """Remove *workspace*'s marker once *journals_left* finds none of its journals.

    Two journals of one install (the record and the deploy store) settle one
    after the other: the first leaves the marker for the second. An ``apm_modules``
    folder the marker created is removed too, when it is empty.
    """
    if journals_left():
        return
    path = marker_path(workspace)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    if path.parent in _CREATED:
        _CREATED.discard(path.parent)
        with contextlib.suppress(OSError):
            path.parent.rmdir()  # only when empty; never a folder this run did not create


# A filesystem that cannot flush a directory says so; any other error is real.
_UNSUPPORTED = {errno.EINVAL, getattr(errno, "ENOTSUP", errno.EINVAL)}
_UNSUPPORTED.add(getattr(errno, "EOPNOTSUPP", errno.EINVAL))


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return  # Windows has no directory handle to flush; NTFS journals the entry
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
    finally:
        os.close(fd)
