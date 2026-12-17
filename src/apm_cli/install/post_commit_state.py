"""Post-commit writes to this clone's .git/apm state never fail a command (#6913, #6938).

The one owner of that rule: a personal-state write queued to run after the
lockfile commit is wrapped here, so a state folder APM cannot write is named once
with its repair and the team command still converges.
"""

from __future__ import annotations

from pathlib import Path


def _unfailing(ctx, root: Path, write):
    """*write*, but a state folder APM cannot write, or a record that became unreadable
    since the scan, never fails the team install (#6913, #6938): the record is not saved
    (so the warning may repeat) and is named once with its repair; its bytes are kept."""

    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    def run() -> None:
        try:
            write()
        except OverlayStateUnreadable as error:  # unreadable since the scan: kept, named once
            logger = getattr(ctx, "logger", None)
            name_unreadable(error, logger.warning) if logger is not None else name_unreadable(error)
        except OSError as exc:
            folder = _state_folder(root, exc)
            logger = getattr(ctx, "logger", None)
            if logger is not None:  # both deferred steps may fail alike: named once a run
                warn = getattr(logger, "warning_once", None) or logger.warning
                warn(
                    f"Could not save the edits APM warned about in {folder} "
                    f"({exc.strerror or exc}); the warning may repeat. Make {folder} "
                    "writable (for example `chmod u+rwx` on it), then rerun."
                )

    return run


def _state_folder(root: Path, exc: OSError):
    """The folder holding this clone's overlay state, from its owner (a linked worktree
    or a nested project keeps it elsewhere); else the folder of the write that failed."""
    from apm_cli.install.overlay_state import state_path
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        located = state_path(root)
    except (OSError, OverlayStateUnreadable):
        located = None
    failed = Path(exc.filename) if exc.filename else None
    if located is not None and (failed is None or located.parent in (failed, *failed.parents)):
        return located.parent
    if failed is not None:  # another folder's write failed (APM's deployment records): name it
        return failed if failed.is_dir() else failed.parent
    return "this clone's overlay state folder"
