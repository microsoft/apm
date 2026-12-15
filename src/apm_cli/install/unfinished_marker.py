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
import os
from collections.abc import Callable
from pathlib import Path

MARKER = ".apm-install-unfinished"


def marker_path(workspace: Path) -> Path:
    """Where *workspace*'s marker lives; ``apm_modules`` is never tracked."""
    return Path(os.path.abspath(workspace)) / "apm_modules" / MARKER


def marked(workspace: Path) -> bool:
    """Whether an install of *workspace* may have left a journal: one stat."""
    return os.path.lexists(marker_path(workspace))


def mark(workspace: Path) -> None:
    """Create *workspace*'s marker before any journal of it reaches APM home.

    The file and its folder entry are flushed, so a crash right after the
    journal write never leaves a journal without its marker.
    """
    path = marker_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


def clear(workspace: Path, journals_left: Callable[[], bool]) -> None:
    """Remove *workspace*'s marker once *journals_left* finds none of its journals.

    Two journals of one install (the record and the deploy store) settle one
    after the other: the first leaves the marker for the second.
    """
    if journals_left():
        return
    with contextlib.suppress(FileNotFoundError):
        marker_path(workspace).unlink()


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return  # Windows has no directory handle to flush; NTFS journals the entry
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
