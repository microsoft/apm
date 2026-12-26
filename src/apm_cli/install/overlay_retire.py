"""Retiring personal-harness files of packages the lock no longer installs (G4/G9).

One dead-owner computation (:func:`dead_personal`: the receipt vs the current lock,
whatever command dropped the package) serves install, prune and uninstall; prune's
dry run previews it. Every file retired is named; an edited one is kept and named
as the developer's edit.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state import (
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


def proven_alive(project_root: Path, lockfile=None) -> set[str] | None:
    """The owners *lockfile* (else the lock on disk) still installs, or ``None`` when no
    readable lock exists: a lost or hand-deleted lock proves no package removed, so
    nothing retires (the lockless path only reports). An empty lock left by the last
    uninstall does prove it."""
    if lockfile is not None:
        return live_owners(lockfile)
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(project_root))
    except Exception:  # unreadable: nothing proven
        return None
    return None if lock is None else live_owners(lock)


def dead_personal(project_root: Path, lockfile=None, receipt=None, *, alive=None) -> frozenset[str]:
    """The ONE dead-owner computation (G4/G9): this clone's receipted personal files
    whose package the current lock (*lockfile*, else the one on disk) no longer
    installs, whatever command dropped it (an uninstall, a hand edit, a pull).
    Install, prune and uninstall retire from it; prune's dry run previews it."""
    if alive is None:
        alive = proven_alive(project_root, lockfile)
    if alive is None:  # no readable lock proves any package removed: report-only
        return frozenset()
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


def retirement_pending(project_root: Path, lockfile) -> bool:
    """Whether this clone holds personal files of packages *lockfile* no longer installs
    (one lstat when there is no overlay state); an unreadable record counts, so the
    run names it."""
    from apm_cli.install.overlay_state import state_path
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        path = state_path(project_root)
        if path is None or not os.path.lexists(path):
            return False
        return bool(dead_personal(project_root, lockfile))
    except (OverlayStateUnreadable, OSError):
        return True


def preview_dead_personal(project_root: Path, lockfile, removed=()) -> list[str]:
    """What prune's dry run says about personal files of packages the lock drops: each
    unedited one it would retire, each edited one it would keep (G9). The owners are
    the lock's survivors after the *removed* keys this prune plans to drop, so the
    preview and the run select the same files. A path git tracks or the team lock
    claims is never offered (as the run), and an unreadable file is kept.
    """
    from apm_cli.install.overlay_lock_claims import LockUnreadableError, lock_claimed
    from apm_cli.install.overlay_pull_risk import cleanup_keeps

    alive = proven_alive(project_root, lockfile)
    if alive is None:
        return []
    deps = getattr(lockfile, "dependencies", None) or {}
    for key in removed:  # every spelling a receipt owner uses for a planned removal
        dep = deps.get(key)
        names = {key, getattr(dep, "repo_url", None), getattr(dep, "local_path", None)}
        alive -= {name for name in names if name} - {"."}
    receipt = load_receipt(project_root)
    dead = sorted(dead_personal(project_root, lockfile, receipt, alive=alive))
    try:  # the run never deletes a path git tracks or the lock claims (retire_personal)
        kept = cleanup_keeps(project_root, dead) | lock_claimed(project_root, dead, strict=True)
    except LockUnreadableError:  # the run deletes nothing then
        return []
    lines = []
    for path in dead:
        if path in kept:
            continue
        try:
            current = file_digest(project_root / path)
        except OSError:  # unproven: the run keeps it
            lines.append(f"keep personal file {path} (it could not be read)")
            continue
        if current is not None and current != receipt[path].sha256:
            lines.append(f"keep your edited personal file {path}")
        elif current is not None:
            lines.append(f"retire personal file {path}")
    return lines


def retire_uninstalled(
    project_root: Path,
    lockfile,
    *,
    before: set[str] | None = None,
    named=None,
    counted=None,
    withheld: Iterable[str] = (),
    noted=None,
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
    from apm_cli.install.overlay_state import state_path
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:  # one stat: no overlay state, nothing to retire (and no ledger read)
        path = state_path(project_root)
        if path is None or not os.path.lexists(path):  # only a truly absent path
            return []
    except (OverlayStateUnreadable, OSError):  # cannot tell: the receipt read names it
        pass
    from apm_cli.core.receipt_orphans import release_team_replaced
    from apm_cli.install.overlay_revisions import drop_dead_notes

    receipt = load_receipt(project_root)
    alive = proven_alive(project_root, lockfile)
    if alive is None:  # no readable lock: report-only, nothing retires
        return []
    unsaved = None
    try:
        drop_dead_notes(project_root, alive)
    except OSError as error:  # a state folder APM cannot write never stops the retirement
        unsaved = error
    dead = dead_personal(project_root, lockfile, receipt, alive=alive)
    if held := frozenset(withheld):  # never a withheld harness's file (#5955 clause 8)
        dead = frozenset(p for p in dead if not receipt[p].consumers & held)
    left = {p for p in dead if before is not None and receipt[p].owner not in before}
    if left and named is not None:  # never retired silently, nor by an unrelated command
        noun = "file" if len(left) == 1 else "files"
        named(
            f"Left {len(left)} personal {noun} of packages no longer installed; the next "
            f"install or prune retires them: {', '.join(sorted(left))}"
        )
    if not dead - left:
        if unsaved is not None:
            raise unsaved
        return []
    result = retire_personal(project_root, set(receipt) - (dead - left), settled=True)
    release_team_replaced(project_root, sorted(result.deleted))  # their records go too
    if result.deleted and named is not None:
        named(retired_line(result.deleted))
    if result.deleted and counted is not None:
        counted(len(result.deleted))  # a run that retired files never reads "No changes"
    notes = kept_edit_lines(result.kept_edited) + result.unknown_lines()
    if (unsaved := unsaved or result.unsaved) is not None:
        for note in notes if noted is not None else ():
            noted(note)  # which files stayed is said whatever the state save did (#7029)
        raise unsaved  # named once by the post-commit owner; the files are retired (#7029)
    return notes


def retire_dead(ctx) -> None:
    """After a committed install that routed no personal records, retire and name the
    personal files of packages the lock dropped (J35 S5: the last dependency removed);
    an install with personal records retires them in its own publish."""
    from apm_cli.install.overlay_policy import policy_withheld
    from apm_cli.lens.ci_scope import is_ci

    if is_ci():  # a CI install changes nothing personal
        return
    # A policy-withheld harness keeps its files and receipt byte for byte (clause 8).
    retire_dead_at(ctx.project_root, getattr(ctx, "logger", None), policy_withheld(ctx))


def retire_dead_at(project_root: Path, logger, withheld: Iterable[str] = ()) -> None:
    """Retire and name *project_root*'s dead-owner personal files against the lock on
    disk; an unreadable record is named and keeps every file."""
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    try:
        notes = retire_uninstalled(
            project_root,
            None,
            withheld=withheld,
            named=logger.info if logger else None,
            counted=getattr(logger, "record_personal_changes", None),
            noted=logger.warning_once if logger else None,
        )
    except OverlayStateUnreadable as error:  # nothing is proven APM's: every file stays
        if logger is not None:
            name_unreadable(error, logger.warning)
        return
    for note in notes if logger is not None else ():
        logger.warning_once(note)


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
        ctx.logger.warning_once(line)
    if kept and getattr(ctx, "diagnostics", None) is not None:
        ctx.diagnostics.retract_skips(kept)  # this line is its one name (G4, J35 step 12)
