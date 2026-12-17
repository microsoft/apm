"""Name an edited personal file a pull can destroy: before the pull, and once after (#5955).

Git treats an excluded file as expendable: a teammate commit at the same path
overwrites it on pull, before APM runs. So APM names an edited, excluded personal
file before any write, and records the edit it named in this clone's overlay state
(``.git/apm``, never the lock). After a pull, a named file git now tracks whose
bytes are no longer the named edit is named once as replaced, even when the
teammate's bytes equal APM's own render. A limit: when no APM run sits between the
edit and the pull, git leaves no trace of the edit, so nothing can name it.
"""

from __future__ import annotations

import os
from pathlib import Path

PERSONAL_OVERWRITE_RISK = (
    "Your edited personal file {path} is kept out of git by APM's exclude block, so a "
    "teammate commit at that path would overwrite it on pull. Edit its source package "
    "({owner}) instead."
)
PERSONAL_REPLACED = (
    "Your personal copy of {path} was replaced by a file git now tracks (a teammate "
    "commit you pulled). APM leaves that file as git checked it out and no longer "
    "treats it as yours."
)
_WARNED = "at_risk"  # overlay state section: {"files": {path: sha256 of the named edit}}


def personal_state_present(project_root: Path) -> bool:
    """Whether this clone has an overlay state file (one stat, no read): only then can a
    receipt name a personal file at risk when no personal harness is selected."""
    from apm_cli.install.overlay_state import state_path
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable
    from apm_cli.integration.write_seam import is_previewing

    if is_previewing():  # the warning names nothing in a preview, and spawns no git
        return False
    try:
        path = state_path(project_root)
    except OverlayStateUnreadable:  # already named once; never blocks the team install
        return False
    return path is not None and path.is_file()


def _warned(state: dict) -> dict[str, str]:
    """The edits this clone named at risk; a missing or malformed section names none."""
    section = state.get(_WARNED)
    files = section.get("files") if isinstance(section, dict) else None
    if not isinstance(files, dict):
        return {}
    return {k: v for k, v in files.items() if isinstance(k, str) and isinstance(v, str)}


def _excluded(root: Path, names) -> set[str]:
    """The *names* APM's exclude block lists for this project."""
    from apm_cli.install.overlay_exclude import block_patterns
    from apm_cli.install.overlay_state import exclude_pattern, exclude_target
    from apm_cli.install.overlay_withhold import exclude_bytes

    located = exclude_target(root) if names else None
    if located is None:
        return set()
    exclude, worktree = located
    try:
        listed = block_patterns(exclude_bytes(exclude).decode("utf-8", "surrogateescape"), worktree)
        offset = root.resolve().relative_to(worktree).as_posix()
    except (OSError, UnicodeDecodeError, ValueError):
        return set()
    return {n for n in names if exclude_pattern(n if offset == "." else f"{offset}/{n}") in listed}


def warn_personal_at_risk(ctx) -> None:
    """Name, before any write, the personal files a pull can destroy or already did (#5955).

    A receipted personal file the developer edited, still under APM's exclude block, is
    named once per run with the risk and the source package to edit instead, and its
    edit is recorded. One git now tracks, with bytes other than its receipt's or other
    than the recorded edit, is named once as replaced; once the install commits its
    receipt row and record are dropped, so it is never retired, re-excluded or named
    again. Unedited files are never named.

    cost: the state file read once (the receipt and the record share it); one lstat per
    receipted file (an aged stat token proves its bytes, else one hash) and one hash per
    recorded edit; one ``git ls-files`` only when some file changed; +1 state write only
    when the recorded set changes.
    """
    from apm_cli.install.harness_overlay import _after_commit
    from apm_cli.install.overlay_state import (
        _bytes_held,
        _offset,
        contained_file,
        file_digest,
        load_receipt,
        save_receipt,
        tracked_if_known,
    )
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, _read_state, _write_state
    from apm_cli.integration.write_seam import is_previewing
    from apm_cli.lens.ci_scope import is_ci

    root = ctx.project_root
    if ctx.logger is None or is_previewing() or is_ci():  # personal runs outside CI only
        return
    if getattr(ctx, "personal_exclude_refused", None):
        return  # the personal layer is off and already named; the team install goes on
    try:
        state = _read_state(root)
    except OverlayStateUnreadable:  # a personal-layer failure never aborts the team install
        return
    receipt = load_receipt(root, state=state)
    every = _warned(state)  # keyed by worktree path: sibling projects share the file
    prefix = "" if (offset := _offset(root)) == "." else offset + "/"
    recorded = {k[len(prefix) :]: v for k, v in every.items() if k.startswith(prefix)}
    recorded = {k: v for k, v in recorded.items() if k in receipt}
    present = {  # a deleted file is missing, not edited: the install restores it
        name for name in receipt if contained_file(root, name) and (root / name).is_file()
    }
    # An unreadable file is never classified: it keeps its receipt and record (C3i).
    unreadable = {name for name in present if not os.access(root / name, os.R_OK)}
    present -= unreadable
    changed = {name for name in present if not _bytes_held(root / name, receipt[name])}
    lost = {
        name
        for name in present & set(recorded)
        if name not in changed and file_digest(root / name) != recorded[name]
    }
    if not changed and not lost and not recorded:
        return
    replaced = sorted(tracked_if_known(root, changed | lost)) if changed | lost else []
    for name in replaced:
        ctx.logger.warning(PERSONAL_REPLACED.format(path=name))
    # A harness promoted to the team this run is named by the promotion path (one line).
    promoted = set(getattr(ctx, "promoted_claims", None) or ())
    at_risk = sorted(_excluded(root, changed - set(replaced) - promoted))
    for name in at_risk:
        owner = receipt[name].owner or "the package that deployed it"
        ctx.logger.warning(PERSONAL_OVERWRITE_RISK.format(path=name, owner=owner))
    others = {
        k: v
        for k, v in every.items()
        if k[len(prefix) :] not in recorded or k[: len(prefix)] != prefix
    }
    keep = {name: recorded[name] for name in (*replaced, *unreadable) if name in recorded}
    mine = {**keep, **{name: file_digest(root / name) or "" for name in at_risk}}
    named = {**others, **{prefix + k: v for k, v in mine.items()}}
    if named != every:

        def record() -> None:
            _write_state(root, _WARNED, {"files": named})

        _after_commit(ctx, _unfailing(ctx, root, record))  # a refused install records nothing (I7)
    if replaced:

        def forget() -> None:
            save_receipt(root, {k: v for k, v in load_receipt(root).items() if k not in replaced})
            left, gone = _warned(_read_state(root)), {prefix + name for name in replaced}
            if left.keys() & gone:
                kept = {k: v for k, v in left.items() if k not in gone}
                _write_state(root, _WARNED, {"files": kept})

        _after_commit(ctx, _unfailing(ctx, root, forget))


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
    if located is not None:
        return located.parent
    return Path(exc.filename).parent if exc.filename else "this clone's overlay state folder"


def warned_pending(project_root: Path, receipt, state: dict) -> bool:
    """Whether a recorded warned edit sits on one of *receipt*'s paths: a replay never
    stands in for the run that names it replaced or clears it (#6840). *state* is the
    overlay state the caller already read; the offset walk runs only with a record."""
    from apm_cli.install.overlay_state import _offset

    every = _warned(state)
    if not every:
        return False
    prefix = "" if (offset := _offset(project_root)) == "." else offset + "/"
    return any(key.startswith(prefix) and key[len(prefix) :] in receipt for key in every)
