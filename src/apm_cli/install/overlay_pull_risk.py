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

import contextlib
import os
from collections.abc import Iterable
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
    if tracked_if_known(root, present - changed - lost):  # adopted by a team commit
        _after_commit(ctx, lambda: release_tracked_personal(root))
    if not changed and not lost and not recorded:
        return
    replaced = sorted(tracked_if_known(root, changed | lost)) if changed | lost else []
    _note_replaced(root, replaced)  # the cleanup this run never retires them (cleanup_keeps)
    for name in replaced:
        ctx.logger.warning(PERSONAL_REPLACED.format(path=name))
    # A harness promoted to the team this run is named by the promotion path (one line).
    promoted = set(getattr(ctx, "promoted_claims", None) or ())
    at_risk = sorted(_excluded(root, changed - set(replaced) - promoted - _dead(ctx, receipt)))
    for name in at_risk:
        owner = receipt[name].owner or "the package that deployed it"
        ctx.logger.warning(PERSONAL_OVERWRITE_RISK.format(path=name, owner=owner))
    if at_risk and getattr(ctx, "diagnostics", None) is not None:
        ctx.diagnostics.retract_skips(at_risk)  # this line is each one's name (#6972)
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
            from apm_cli.core.receipt_orphans import release_team_replaced

            # Records first: if that fails, the claim stays and cleanup_keeps still
            # keeps the file (fail closed), never a claim gone with its record left.
            freed = release_team_replaced(root, replaced)  # none after an unreadable lock
            save_receipt(root, {k: v for k, v in load_receipt(root).items() if k not in freed})
            left, gone = _warned(_read_state(root)), {prefix + name for name in freed}
            if left.keys() & gone:
                kept = {k: v for k, v in left.items() if k not in gone}
                _write_state(root, _WARNED, {"files": kept})

        _after_commit(ctx, _unfailing(ctx, root, forget))


def _dead(ctx, receipt) -> set[str]:
    """Edited files of packages the lock no longer installs: no source package is left
    to edit, so no pull-risk advice names one; the retirement keeps and names them (G9)."""
    lockfile = getattr(ctx, "existing_lockfile", None)
    if lockfile is None:
        return set()
    from apm_cli.install.overlay_retire import dead_personal

    return set(dead_personal(ctx.project_root, lockfile, receipt))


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


def release_tracked_personal(project_root: Path) -> frozenset[str]:
    """Drop this clone's personal claims on paths git now tracks, and APM's deployment
    records of them: ownership passes to git and no deleter retires them (t5a, QL rule:
    a PERSONAL record now tracked, bytes equal or not, drops its record, never deletes).
    An unreadable record or git that cannot say drops nothing (fail closed)."""
    from apm_cli.core.receipt_orphans import release_team_replaced
    from apm_cli.install.overlay_state import load_receipt, save_receipt, tracked_if_known
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable:
        return frozenset()
    tracked = tracked_if_known(project_root, receipt) if receipt else frozenset()
    if not tracked:
        return frozenset()
    # Records first; only what that freed drops its claim (an unreadable lock: none).
    freed = release_team_replaced(project_root, sorted(tracked))
    if freed:
        save_receipt(project_root, {k: v for k, v in receipt.items() if k not in freed})
    return freed


# The paths this run's scan found replaced by a file git tracks, per project root.
_REPLACED_MEMO = "pull-risk-replaced-by-tracked"


def _note_replaced(root: Path, names: list[str]) -> None:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_REPLACED_MEMO)
    if memo is not None and names:
        memo.setdefault(os.path.abspath(root), set()).update(names)


def live_personal(project_root: Path, *, user_scope: bool = False) -> frozenset[str]:
    """This clone's proven personal files, which no deploy-free command retires (FdAbT,
    #6916; moved here so every ownership read lives with :func:`cleanup_keeps`)."""
    if user_scope:
        return frozenset()
    from apm_cli.install.overlay_state import excluded_personal_files

    return excluded_personal_files(project_root)


def personal_claims(project_root: Path) -> frozenset[str]:
    """Paths this clone's personal receipt claims, for receipt cleanup's pending-work count
    (#6923). Not a keep decision; deleters use cleanup_keeps. An unreadable record claims
    none here, which can only ADD pending work (fail-safe), while cleanup_keeps claims
    every path on an unreadable record and keeps it."""
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        return frozenset(load_receipt(project_root))
    except OverlayStateUnreadable:
        return frozenset()


def missing_personal(project_root: Path) -> frozenset[str]:
    """Receipted personal files absent before this run writes (#6608 C3d 2(b)): a
    restore matches its receipt bytes, yet it is a write the run names and counts.
    Only a missing entry is absent; an entry that cannot be examined is not claimed.
    cost: one lstat per personal receipt row, on runs with personal targets only."""
    from apm_cli.install.overlay_state import load_receipt

    missing = set()
    for path in load_receipt(project_root):
        try:
            os.lstat(project_root / path)
        except (FileNotFoundError, NotADirectoryError):
            missing.add(path)
        except OSError:
            continue
    return frozenset(missing)


def _receipt_refusal(project_root: Path, receipt, state: dict | None = None) -> str | None:
    """Why the receipted personal state on disk is not what a replay would leave: a
    receipted file is missing or edited, or its exclude block is not current (FWc55)."""
    from apm_cli.install.overlay_state import _bytes_held, exclude_current

    for path, entry in receipt.items():  # one lstat each: missing, then the same owner
        try:  # an edit is never replayed: the full run names its pull risk (#6840)
            status = os.lstat(project_root / path)
        except OSError:
            return "personal output missing"
        if not _bytes_held(project_root / path, entry, status):
            return "personal file edited"

    if receipt and not exclude_current(project_root, receipt, state=state):
        return "personal exclude block missing"  # present files a removed block exposes
    return None


def personal_retirement_pending(project_root: Path, receipt: dict | None = None) -> bool:
    """Whether this clone's personal receipt still claims a package's file git does not
    track: with no dependency declared, a plain install owes its retirement (a retry after
    a denied cleanup, #6913; git that cannot say counts). *receipt*: one already read."""
    from apm_cli.install.overlay_state import TrackingUnknownError, load_receipt, tracked_paths
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    try:
        rows = load_receipt(project_root) if receipt is None else receipt
    except OverlayStateUnreadable as error:  # named once; its bytes kept, nothing proven
        name_unreadable(error)
        return False
    # Only a named package's claim: the project's own (".") and an owner-less row are not.
    owed = {path for path, entry in rows.items() if entry.owner not in ("", ".")}
    try:
        return bool(owed and owed - tracked_paths(project_root, owed))
    except TrackingUnknownError:
        return True


def retirement_owed(project_root: Path, manifest, receipt: dict) -> str | None:
    """Why a dependency-free replay owes the full run's personal retirement, or None."""
    if manifest.get_all_apm_dependencies() or not personal_retirement_pending(
        project_root, receipt
    ):
        return None
    return "personal retirement pending"


def proven_personal(project_root: Path) -> frozenset[str]:
    """This clone's personal copies whose bytes are still the ones APM recorded (#6608 I7):
    each is the developer's own, not the team deploy's to withdraw or to name. The second
    ownership read beside :func:`cleanup_keeps` (moved from frozen_withdrawal, t5a)."""
    from apm_cli.install.overlay_state import file_digest, load_receipt

    return frozenset(
        name
        for name, entry in load_receipt(project_root).items()
        if file_digest(project_root / name) == entry.sha256
    )


def cleanup_keeps(project_root: Path, paths: list[str]) -> frozenset[str]:
    """The tracked *paths* orphan and stale cleanup never retire: the one ownership
    predicate for a personal output git tracks (#5955 t5a, 8eXZ, J29).

    Kept: a path this run's scan classified as replaced by a file git tracks (a
    teammate commit holds it now, even with APM's own bytes), and any path this
    clone's personal receipt claims that git tracks (a personal output since
    force-added). An unreadable personal record claims every path, and git that
    cannot say keeps every claimed path (fail closed). A path the team lock claims
    is a team record and is not kept (the lock wins; an unreadable lock keeps), and a
    team deployment no lock records is not kept, tracked or not (J29, I1).
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.overlay_state import load_receipt, tracked_or_all
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_state

    try:
        unreadable = unreadable_state(project_root) is not None
        claimed = (
            frozenset(paths) if unreadable else frozenset(load_receipt(project_root, strict=True))
        )
    except OverlayStateUnreadable:
        claimed = frozenset(paths)
    memo = invocation_memo(_REPLACED_MEMO)
    replaced = (memo or {}).get(os.path.abspath(project_root), set())
    claimed = (claimed | replaced).intersection(paths)
    if claimed:  # the lock wins: a path the team lock claims is a team record (J29)
        from apm_cli.install.overlay_lock_claims import LockUnreadableError, lock_claimed

        with contextlib.suppress(LockUnreadableError):  # unreadable: keep (fail closed)
            claimed -= lock_claimed(project_root, claimed, strict=True)
    return tracked_or_all(project_root, claimed) if claimed else frozenset()


def withheld_personal(
    project_root: Path, paths: list[str], withheld: Iterable[str]
) -> frozenset[str]:
    """The *paths* this clone's personal receipt claims for a *withheld* harness (its
    writer or a shared reader); none when nothing is withheld (no receipt read). When the
    record is unreadable (even once this command named it: unreadable_state reads past
    the memo), every shared-root path. Moved verbatim from receipt_orphans (#6915 R',
    L1c): the caller KEEPS what this returns, so an unreadable record claiming every
    shared-root path can only keep more, never delete a personal file (fail-safe)."""
    from apm_cli.core.receipt_orphans import _shared_root_paths

    harnesses = frozenset(withheld)
    if not harnesses:
        return frozenset()
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_state

    if unreadable_state(project_root) is not None:
        return _shared_root_paths(paths)
    try:
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable:  # nothing proves a shared-root path is not personal
        return _shared_root_paths(paths)
    return frozenset(
        path for path in paths if path in receipt and receipt[path].consumers & harnesses
    )


def keep_edited_personal(ctx, conflicts) -> list:
    """Drop the preflight conflicts on this clone's receipt-owned personal files the
    developer edited (G4): APM wrote them, so they are never foreign. Each is kept per
    file (the deploy writes over none, and its pull-risk line names it) while the rest
    of the harness deploys and retires as usual. Under ``unmanaged_files: deny`` the
    conflict stands; an unreadable record proves no file APM's (fail closed)."""
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    policy = getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    from apm_cli.policy.schema import unmanaged_deny_refuses

    if not conflicts or not personal or unmanaged_deny_refuses(policy):
        return list(conflicts)
    from apm_cli.install.overlay_state import file_digest, personal_claims
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        claims = personal_claims(ctx.project_root, personal)
    except OverlayStateUnreadable:
        return list(conflicts)
    kept: set[str] = set()
    for conflict in conflicts:
        claim = claims.get(conflict.path)
        try:  # unreadable bytes prove nothing: the conflict stays for the withhold path
            current = file_digest(ctx.project_root / conflict.path) if claim else None
        except OSError:
            current = None
        if current is not None and claim[1] != f"sha256:{current}":
            kept.add(conflict.path)
    ctx.kept_edits = frozenset(
        {*getattr(ctx, "kept_edits", ()), *kept}
    )  # never retired as an orphan
    named = _excluded(ctx.project_root, kept) if kept else set()
    if named and ctx.diagnostics is not None:
        ctx.diagnostics.retract_skips(named)  # the pull-risk line is each one's one name
    return [conflict for conflict in conflicts if conflict.path not in kept]
