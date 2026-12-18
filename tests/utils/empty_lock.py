"""The lock the last package's uninstall keeps (#3188).

``apm uninstall`` of the last package keeps an empty ``apm.lock.yaml`` so a
teammate's pull still has a baseline to clean up against (QL and regent
rulings, 2026-12-13 12:30). Tests that pinned the old deletion assert this.
"""

from __future__ import annotations

from pathlib import Path

import yaml

# Exactly what the CLI writes for the kept lock: no MCP, LSP or local-file claim.
_EMPTY_LOCK_KEYS = frozenset(
    {
        "lockfile_version",
        "generated_at",
        "apm_version",
        "manifest_targets",
        "dependencies",
        "deployments",
    }
)


def is_empty_lock_text(text: str | bytes | None) -> bool:
    """Whether *text* is the lock the last uninstall keeps: it claims nothing.

    Its keys are a subset of the empty-lock shape, ``dependencies`` and
    ``deployments`` are empty lists, and ``manifest_targets`` (a record of the
    declared targets, not a claim) is a list of target names.
    """
    if text is None:
        return False
    if isinstance(text, bytes):
        text = text.decode("utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not set(data) <= _EMPTY_LOCK_KEYS:
        return False
    targets = data.get("manifest_targets", [])
    return (
        data.get("dependencies") == []
        and data.get("deployments", []) == []
        and isinstance(targets, list)
        and all(isinstance(target, str) for target in targets)
    )


def is_empty_lock(path: Path) -> bool:
    """Whether *path* holds the empty lock the last uninstall keeps."""
    return path.is_file() and is_empty_lock_text(path.read_text(encoding="utf-8"))
