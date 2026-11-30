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


def remove_unedited_scripts(
    project_root: Path,
    rows: Collection[str],
    recorded: dict[str, str],
    targets: Any,
    edited: set[str] | None = None,
) -> set[str]:
    """Remove deployed hook scripts whose bytes still match the lock; edits are kept.

    Returns the rows whose file could not be removed, including a present file
    whose path is refused; their claims must stay. A kept edited script's row
    is added to *edited*: its claim goes, so the caller must name it (R85).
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
            continue
        try:
            digest = recorded.get(value)
            if digest is None or digest == compute_file_hash(path):
                write_seam.unlink(path)
                removed.setdefault(root, []).append(path)
            elif edited is not None:
                edited.add(value)
        except OSError:
            failed.add(value)
    for root, paths in removed.items():
        BaseIntegrator.cleanup_empty_parents(paths, root)
    return failed


def note_unmanaged_script(path: str, slug: str, logger: Any, diagnostics: Any) -> None:
    """Name one edited hook script a retirement kept and stopped claiming (R85)."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    message = kept_note(
        printable_ascii_text(path),
        f"you edited it, so it is no longer managed by APM (local bundle '{slug}')",
        "Delete it by hand if you no longer need it.",
    )
    if diagnostics is not None:
        diagnostics.warn(message=message, package=slug)
    elif logger is not None:
        logger.warning(message)
