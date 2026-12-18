"""Post-commit writes to this clone's .git/apm state never fail a command (#6913, #6938).

The one owner of that rule: a personal-state write queued to run after the
lockfile commit is wrapped here, so a state folder APM cannot write is named once
with its repair and the team command still converges.
"""

from __future__ import annotations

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
    root: Path,
    write,
    logger,
    *,
    what: str,
    after: str = "the warning may repeat",
    state_only: bool = False,
):
    """Run *write* (a post-commit .git/apm state write) and return its result; when the
    state folder cannot be written, or the record became unreadable, the command still
    converges (#6982): nothing is saved, the failure is named once a run with its repair
    through *logger*, and ``None`` is returned. *what* names what was not saved, *after*
    what happens next. With *state_only*, an OSError outside the state folder still raises:
    only the personal state may fail soft. One line names a folder once per command."""
    from apm_cli.install.overlay_state_file import name_unreadable

    try:
        return write()
    except OverlayStateUnreadable as error:  # unreadable since the scan: kept, named once
        name_unreadable(error, logger.warning) if logger is not None else name_unreadable(error)
    except OSError as exc:
        if state_only and not _in_state_folder(root, exc):
            raise
        folder = _state_folder(root, exc)
        if logger is not None and _first_naming(logger, folder):
            warn = logger.warning
            warn(
                f"Could not save {what} in {folder} ({exc.strerror or exc}); {after}. "
                f"Make {folder} writable (for example `chmod u+rwx` on it), then rerun."
            )
    return None


def guarded(ctx, action):
    """*action*, a step queued to run once the install's lockfile commits, whose write to
    this clone's .git/apm state never fails the install (#6982: save_choice on a first
    install, the receipt publish): only the personal state is not saved, named once."""
    root = getattr(ctx, "project_root", None)
    if root is None:
        return action

    def run() -> None:
        unfailing_state_write(
            root,
            action,
            getattr(ctx, "logger", None),
            what="this clone's personal harness state",
            after="APM will retry on the next install",
            state_only=True,
        )

    return run


def _first_naming(logger, folder) -> bool:
    """True the first time this command names *folder* (several steps may fail alike)."""
    named = logger.__dict__.setdefault("_apm_unwritable_state", set())
    if str(folder) in named:
        return False
    named.add(str(folder))
    return True


def _in_state_folder(root: Path, exc: OSError) -> bool:
    """Whether the write that failed was to this clone's .git/apm state (its owner
    locates the folder: a linked worktree or a nested project keeps it elsewhere)."""
    from apm_cli.install.overlay_state import state_path

    try:
        located = state_path(root)
    except (OSError, OverlayStateUnreadable):
        return False
    failed = Path(exc.filename).absolute() if exc.filename else None
    folder = located.parent.absolute() if located is not None else None
    return failed is not None and folder is not None and folder in (failed, *failed.parents)


def _state_folder(root: Path, exc: OSError):
    """The folder holding this clone's overlay state, from its owner (a linked worktree
    or a nested project keeps it elsewhere); else the folder of the write that failed."""
    from apm_cli.install.overlay_state import state_path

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
