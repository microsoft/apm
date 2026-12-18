"""Post-commit writes to this clone's .git/apm state never fail a command (#6913, #6938).

The one owner of that rule: a personal-state write queued to run after the
lockfile commit is wrapped here, so a state folder APM cannot write is named once
with its repair and the team command still converges.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from apm_cli.install.overlay_state_file import OverlayStateUnreadable


def _unfailing(ctx, root: Path, write):
    """*write*, but a state folder APM cannot write, or a record that became unreadable
    since the scan, never fails the team install (#6913, #6938): the record is not saved
    (so the warning may repeat) and is named once with its repair; its bytes are kept."""

    def run() -> None:
        unfailing_state_write(
            root, write, getattr(ctx, "logger", None), what="the edits APM warned about"
        )

    return run


def unfailing_state_write(
    root: Path, write, logger, *, what: str, after: str = "the warning may repeat"
):
    """Run *write* (a post-commit .git/apm state write) and return its result; when the
    state folder cannot be written, or the record became unreadable, the command still
    converges (#6982): nothing is saved, the failure is named once a run with its repair
    through *logger*, and ``None`` is returned. *what* names what was not saved, *after*
    what happens next."""
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    try:
        return write()
    except OverlayStateUnreadable as error:  # unreadable since the scan: kept, named once
        name_unreadable(error, logger.warning) if logger is not None else name_unreadable(error)
    except OSError as exc:
        folder = _state_folder(root, exc)
        if logger is not None:  # several post-commit steps may fail alike: named once a run
            warn = getattr(logger, "warning_once", None) or logger.warning
            warn(
                f"Could not save {what} in {folder} ({exc.strerror or exc}); {after}. "
                f"Make {folder} writable (for example `chmod u+rwx` on it), then rerun."
            )
    return None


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


@contextmanager
def exclude_kept_on_failure(project_root: Path):
    """Restore .git/info/exclude byte for byte when the state write in the block fails.

    Law C (#6982): a retirement whose receipt cannot be saved leaves the exclude block
    as it was. Only a shrinking receipt uses this: its old lines name files already
    retired, so restoring them never exposes a personal file to git.
    """
    from apm_cli.install.overlay_state import exclude_target

    located = exclude_target(project_root)
    before = located[0].read_bytes() if located is not None and located[0].is_file() else None
    try:
        yield
    except (OSError, OverlayStateUnreadable):
        if located is not None and before is not None and located[0].read_bytes() != before:
            from apm_cli.utils.atomic_io import atomic_write_text

            text = before.decode("utf-8", "surrogateescape")
            atomic_write_text(
                located[0], text, normalize_line_endings=False, errors="surrogateescape"
            )
        raise
