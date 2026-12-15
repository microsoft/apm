"""Hook script retirement for local bundles: remove unedited copies, name kept edits.

Split from :mod:`apm_cli.install.local_bundle_hook_trust`, which decides what a
bundle's retirement covers; this module acts on the script files it names.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path
from typing import Any

from apm_cli.install.local_bundle_hook_trust import _script_path


def held_scripts(
    project_root: Path, rows: Collection[str], recorded: dict[str, str], targets: Any
) -> dict[str, str]:
    """Bundle scripts a drop may not delete: row -> ``"edited"``, ``"unprovable"`` or
    ``"unreadable"`` (R94b).

    A script the user already deleted (S3) is not held; a path now holding a
    directory, FIFO or other non-regular file is held as unreadable, never read.
    """
    from apm_cli.utils.content_hash import compute_file_hash

    held: dict[str, str] = {}
    for value in rows:
        found = _script_path(project_root, value, targets)
        if found is None or not os.path.lexists(found[0]):
            continue
        if not found[0].is_file():
            held[value] = "unreadable"
            continue
        digest = recorded.get(value)
        if digest is None:
            held[value] = "unprovable"
        elif digest != compute_file_hash(found[0]):
            held[value] = "edited"
    return held


def remove_unedited_scripts(
    project_root: Path,
    rows: Collection[str],
    recorded: dict[str, str],
    targets: Any,
    kept: dict[str, str] | None = None,
) -> set[str]:
    """Remove deployed hook scripts whose bytes provably match the lock; keep the rest.

    Returns the rows whose file could not be removed, including a present file
    whose path is refused; their claims must stay. A script that was edited
    (S2), or whose bytes APM never recorded (S4, unprovable), is kept and its row
    is added to *kept* with that reason; its claim stays and the caller names it.
    A script the user already deleted (S3) is neither kept nor named.
    """
    from apm_cli.integration import write_seam
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.utils.content_hash import compute_file_hash

    removed: dict[Path, list[Path]] = {}
    failed: set[str] = set()
    for value in rows:
        found = _script_path(project_root, value, targets)
        if found is None:
            spelled = Path(value) if Path(value).is_absolute() else project_root / value
            if os.path.lexists(spelled):
                failed.add(value)
            continue
        path, root = found
        if not path.is_file():
            if os.path.lexists(path):  # replaced by a non-regular file: its claim stays
                if kept is not None:
                    kept[value] = "unreadable"
                else:
                    failed.add(value)
            continue
        try:
            digest = recorded.get(value)
            if digest is not None and digest == compute_file_hash(path):
                write_seam.unlink(path)
                removed.setdefault(root, []).append(path)
            elif kept is not None:
                kept[value] = "edited" if digest is not None else "unprovable"
        except OSError:
            failed.add(value)
    for root, paths in removed.items():
        BaseIntegrator.cleanup_empty_parents(paths, root)
    return failed


def note_kept_script(
    path: str, slug: str, logger: Any, diagnostics: Any, reason: str = "edited"
) -> None:
    """Name one hook script a retirement kept; its claim stays (R85, R94b S2/S4)."""
    from apm_cli.integration.cleanup_verdict import kept_file_line
    from apm_cli.utils.diagnostics import printable_ascii_text

    # One owner for the kept line (R143): this only supplies the bundle context.
    message = kept_file_line(
        printable_ascii_text(path),
        reason if reason in ("edited", "unreadable") else "unproven",
        owner=f"local bundle '{printable_ascii_text(slug)}'",
        claim_kept=True,
    )
    if diagnostics is not None:
        diagnostics.warn(message=message, package=slug)
    elif logger is not None:
        logger.warning(message)
