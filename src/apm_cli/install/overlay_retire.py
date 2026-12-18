"""Retiring personal-harness files of packages the lock no longer installs (G4/G9).

One dead-owner computation (:func:`dead_personal`: the receipt vs the current lock,
whatever command dropped the package) serves install, prune and uninstall; prune's
dry run previews it. Every file retired is named; an edited one is kept and named
as the developer's edit.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state import (
    committed_live_owners,
    file_digest,
    live_owners,
    load_receipt,
    retire_personal,
)


def retired_line(deleted: Iterable[str]) -> str:
    """The one line naming each personal file a retirement deleted (G4: never silent)."""
    names = sorted(deleted)
    noun = "file" if len(names) == 1 else "files"
    return f"Removed {len(names)} personal {noun} APM no longer deploys: {', '.join(names)}"


def dead_personal(project_root: Path, lockfile=None, receipt=None, *, alive=None) -> frozenset[str]:
    """The ONE dead-owner computation (G4/G9): this clone's receipted personal files
    whose package the current lock (*lockfile*, else the one on disk) no longer
    installs, whatever command dropped it (an uninstall, a hand edit, a pull).
    Install, prune and uninstall retire from it; prune's dry run previews it."""
    if alive is None:
        alive = (
            live_owners(lockfile) if lockfile is not None else committed_live_owners(project_root)
        )
    rows = load_receipt(project_root) if receipt is None else receipt
    return frozenset(
        path for path, entry in rows.items() if entry.owner and entry.owner not in alive
    )


def kept_edit_lines(kept: Iterable[str]) -> list[str]:
    """One line per edited personal file a retirement kept: APM wrote it and the
    developer edited it since, never "APM did not write" it (G4)."""
    from apm_cli.core.remediation import kept_note

    return [
        kept_note(
            f"your edited personal file {path}",
            "edited since APM deployed it",
            "Delete it yourself if you no longer need it.",
        )
        for path in kept
    ]


def preview_dead_personal(project_root: Path, lockfile) -> list[str]:
    """What prune's dry run says about personal files of packages the lock dropped:
    each unedited one it would retire, each edited one it would keep (G9)."""
    receipt = load_receipt(project_root)
    lines = []
    for path in sorted(dead_personal(project_root, lockfile, receipt)):
        current = file_digest(project_root / path)
        if current is not None and current != receipt[path].sha256:
            lines.append(f"keep your edited personal file {path}")
        elif current is not None:
            lines.append(f"retire personal file {path}")
    return lines


def retire_uninstalled(
    project_root: Path, lockfile, *, before: set[str] | None = None, named=None, counted=None
) -> list[str]:
    """Retire the personal files of packages *lockfile* no longer installs (uninstall
    removes what install deployed, personal outputs included); returns one kept
    note per edited file left in place. With *before* (the owners the lock installed
    before this command), only the packages this command removed retire: another
    package's dead entry is the next install's to name and retire (G4). *named*
    receives the line naming the files deleted."""
    from apm_cli.core.scope import is_user_scope_root

    if is_user_scope_root(project_root):
        return []  # user scope selects no personal harness, so it holds no receipt
    from apm_cli.core.receipt_orphans import release_team_replaced
    from apm_cli.install.overlay_revisions import drop_dead_notes

    receipt = load_receipt(project_root)
    alive = live_owners(lockfile) if lockfile is not None else committed_live_owners(project_root)
    drop_dead_notes(project_root, alive)
    dead = dead_personal(project_root, lockfile, receipt, alive=alive)
    left = {p for p in dead if before is not None and receipt[p].owner not in before}
    if left and named is not None:  # never retired silently, nor by an unrelated command
        noun = "file" if len(left) == 1 else "files"
        named(
            f"Left {len(left)} personal {noun} of packages no longer installed for "
            f"'apm install' or 'apm prune': {', '.join(sorted(left))}"
        )
    if not dead - left:
        return []
    result = retire_personal(project_root, set(receipt) - (dead - left))
    release_team_replaced(project_root, sorted(result.deleted))  # their records go too
    if result.deleted and named is not None:
        named(retired_line(result.deleted))
    if result.deleted and counted is not None:
        counted(len(result.deleted))  # a run that retired files never reads "No changes"
    return kept_edit_lines(result.kept_edited) + result.unknown_lines()


def retire_dead(ctx) -> None:
    """After a committed install that routed no personal records, retire and name the
    personal files of packages the lock dropped (J35 S5: the last dependency removed);
    an install with personal records retires them in its own publish."""
    retire_dead_at(ctx.project_root, getattr(ctx, "logger", None))


def retire_dead_at(project_root: Path, logger) -> None:
    """Retire and name *project_root*'s dead-owner personal files against the lock on
    disk; an unreadable record is named and keeps every file."""
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    try:
        notes = retire_uninstalled(
            project_root,
            None,
            named=logger.info if logger else None,
            counted=getattr(logger, "record_personal_changes", None),
        )
    except OverlayStateUnreadable as error:  # nothing is proven APM's: every file stays
        if logger is not None:
            name_unreadable(error, logger.warning)
        return
    for note in notes if logger is not None else ():
        logger.warning(note)


def retirement_owed(manifest, receipt) -> bool:
    """Whether a replay must decline because a full run owes a retirement: no
    dependency is declared while the receipt holds a package's personal file (J35 S5,
    the last dependency dropped). cost: none; the manifest and receipt are in hand."""
    if manifest.get_all_apm_dependencies():
        return False
    return any(entry.owner not in ("", ".") for entry in receipt.values())


def name_kept_personal(ctx, kept: Iterable[str]) -> None:
    """Name once each edited personal file an install's retirement left in place (#6608).

    Uninstall and ``apm targets remove --local`` name theirs; an install that
    stops deploying a file the developer changed says so the same way.
    """
    if not getattr(ctx, "logger", None):
        return
    if hasattr(kept, "unknown_lines"):  # a RetireResult: name what unknown tracking kept
        for line in kept.unknown_lines():
            ctx.logger.warning(line)
        kept = kept.kept_edited
    kept = tuple(kept)
    for line in kept_edit_lines(kept):
        ctx.logger.warning(line)
    if kept and getattr(ctx, "diagnostics", None) is not None:
        ctx.diagnostics.retract_skips(kept)  # this line is its one name (G4, J35 step 12)
