"""The lock the last package's uninstall keeps (#3188).

``apm uninstall`` of the last package keeps an empty ``apm.lock.yaml`` so a
teammate's pull still has a baseline to clean up against (QL and regent
rulings, 2026-12-13 12:30). Tests that pinned the old deletion assert this.
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.deps.lockfile import LockFile


def is_empty_lock_text(text: str | bytes | None) -> bool:
    """Whether *text* is a lockfile that records no dependency and no deployment."""
    if text is None:
        return False
    if isinstance(text, bytes):
        text = text.decode("utf-8")
    lock = LockFile.from_yaml(text)
    return not lock.dependencies and not lock.deployment_ledger.records


def is_empty_lock(path: Path) -> bool:
    """Whether *path* holds the empty lock the last uninstall keeps."""
    return path.is_file() and is_empty_lock_text(path.read_text(encoding="utf-8"))
