"""Uninstall's notes on hook files and entries kept for the user (R143a, R189c, #4962)."""

from __future__ import annotations

import json
from pathlib import Path

from ...core.remediation import kept_note


def _hook_keeps_before_cleanup(project_root, lockfile, targets, buckets, logger, *, user_scope):
    """Name a user twin's kept script (R189c), then the shared kept lines (R143a)."""
    from ...integration._hook_dropped_targets import shared_edited_entry_lines
    from ...integration.hook_merge_keeps import name_former_twins

    if buckets and buckets.get("hooks"):
        buckets["hooks"] -= name_former_twins(
            project_root, targets, buckets["hooks"], logger.warning
        )
    return shared_edited_entry_lines(project_root, lockfile, targets, user_scope=user_scope)


def _warn_emptied_hook_files_kept(logger, kept_paths) -> None:
    """Name each emptied hook file kept without deletion evidence and still hook-free (#4962)."""
    for kept_path in sorted(kept_paths):
        try:
            data = json.loads(Path(kept_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and not data.get("hooks"):
            logger.warning(
                kept_note(
                    kept_path,
                    "it holds no hooks, but APM cannot show it created this file",
                    "Delete it manually if it is no longer needed.",
                )
            )
