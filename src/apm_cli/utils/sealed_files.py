"""Verified file bytes that readers use instead of the file on disk (#5838).

A cached local plugin image is reused only after its manifest and skill-source
receipt were checked against a fresh in-memory synthesis. The image stays
writable for the rest of the run, so later readers take those verified bytes
from here, never the file. Keys are logical absolute paths, never resolved, so
a link swapped in after the check cannot redirect a lookup.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

_LOCK = threading.Lock()
_SEALED: dict[str, bytes] = {}


def _key(path: str | Path) -> str:
    return os.path.normpath(os.path.abspath(os.fspath(path)))


def seal(path: str | Path, data: bytes) -> None:
    """Serve *data* for *path* for the rest of this process."""
    with _LOCK:
        _SEALED[_key(path)] = data


def sealed(path: str | Path) -> bytes | None:
    """The verified bytes for *path*, or None when it was never sealed."""
    with _LOCK:
        return _SEALED.get(_key(path))
