"""Putting a failed or interrupted install's ``apm.yml`` back (#5707, #6398, #6649).

The restore is the one publisher of a snapshot over apm.yml, for both an in-process
rollback and a replayed record. It publishes only while apm.yml and the file it
restores are still the entries the caller's ownership check proved: a save landing
after that check stays, and the snapshot is kept beside it as recovery data.
"""

from __future__ import annotations

import contextlib
import functools
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.utils.path_security import rename_in, unlink_in

if TYPE_CHECKING:
    from apm_cli.install.manifest_journal import ManifestJournal


def restore_manifest_from_snapshot(
    manifest_path: Path, snapshot: bytes, judged: tuple | None = None
) -> None:
    """Atomically replace *manifest_path* (a link's referent) with byte-exact *snapshot*.

    apm.yml is user-authored: a link the user made stays a link and its target
    gets the restored bytes, as :meth:`ManifestJournal.publish` writes it (R105
    as amended); renaming onto the link would replace it. *judged* is
    :func:`~apm_cli.utils.atomic_io.entries_identity` of apm.yml and the file it
    restores, taken when the caller proved the bytes there are not the user's;
    without it the restore takes its own at its start.
    """
    from apm_cli.install.manifest_journal import _resolved, user_edit_kept
    from apm_cli.utils.atomic_io import entries_identity, refuse_changed, umask_file_mode

    if user_edit_kept(manifest_path):
        return  # the commit point kept the user's edit: nothing to put back (#6467)
    destination = _resolved(manifest_path)
    if judged is None:
        judged = entries_identity(manifest_path, destination)  # the link and the file restored
    try:  # publish kept the file's mode, so the file on disk still carries the user's (#6398)
        mode = stat.S_IMODE(os.stat(destination).st_mode)
    except FileNotFoundError:
        mode = umask_file_mode(destination)
    fd, temporary_name = tempfile.mkstemp(
        prefix="apm-restore-",
        dir=str(destination.parent),
    )
    try:
        if mode is not None:  # mkstemp creates 0600
            if hasattr(os, "fchmod"):
                os.fchmod(fd, mode)
            else:
                os.chmod(temporary_name, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(snapshot)
    except BaseException:
        with contextlib.suppress(OSError):
            unlink_in(None, Path(temporary_name))
        raise
    try:
        refuse_changed(judged, manifest_path, destination)  # a save since the check stays
    except OSError:
        raise ManifestKept(
            f"{manifest_path} changed after the install checked it, so that newer save was "
            f"kept; the prior manifest snapshot is retained at {temporary_name} for recovery"
        ) from None
    try:
        rename_in(None, Path(temporary_name), destination)
    except OSError as exc:
        raise OSError(
            f"Could not restore {manifest_path}: {exc}. "
            f"Prior manifest snapshot retained at {temporary_name} for recovery."
        ) from exc


class ManifestKept(OSError):
    """apm.yml changed after the caller's ownership check: the newer save stays (#6649)."""


def remove_created_manifest(manifest_path: Path, judged: tuple) -> None:
    """Remove the apm.yml an install created, only while it and the file it names are
    still the entries *judged* (taken before the ownership read) names: a save since,
    even of the same bytes, stays, and :class:`ManifestKept` says so."""
    from apm_cli.install.manifest_journal import _resolved
    from apm_cli.utils.atomic_io import refuse_changed

    try:
        refuse_changed(judged, manifest_path, _resolved(manifest_path))
    except OSError:
        raise ManifestKept(
            f"{manifest_path} changed after the install checked it, so that newer save was kept"
        ) from None
    unlink_in(None, manifest_path)


def note_kept(journal: Any, manifest: Path, logger: Any, kept: ManifestKept) -> None:
    """A rollback that kept the user's save of *manifest*: mark *journal*'s record kept,
    so no replay restores or removes over that save, and name the save (#6649)."""
    if journal is not None:
        mark_kept(journal.path, journal.workspace, manifest)
    if logger is not None:
        logger.warning(f"{kept}.")


def mark_kept(path: Path, workspace: Path, manifest: Path) -> None:
    """Record that the user's save of *manifest* is the file now (#6649): the next replay
    retires the record and names it, never restoring or removing anything. A record is
    single-unit by construction: it names one apm.yml, while lockfile and deploy restores
    live in the deploy journal, so retiring it drops no other restore. Only a record that
    names *manifest* itself is marked; its prior snapshot is stored as it was read."""
    import base64

    from apm_cli.install.manifest_journal import _load, _write

    with contextlib.suppress(OSError, ValueError):  # no record to mark: nothing replays
        record = _load(path, workspace)
        if record["manifest"] == str(Path(os.path.abspath(manifest))):
            prior = record["prior"]  # _load decodes it; the record keeps it base64
            encoded = base64.b64encode(prior).decode("ascii") if prior is not None else None
            _write(path, {**record, "prior": encoded, "kept": True})


def keep_unrestored_snapshot(manifest_path: Path, snapshot: bytes | None, logger: Any) -> None:
    """Keep *snapshot* beside the link, which now names another file: never restore through it.

    With no prior content (``None``) there is nothing to recover: no copy is written and
    the warning claims none (#6664)."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    line = (
        f"{manifest_path.name} now links to a different file than when this install "
        f"started, so it was not restored."
    )
    if snapshot is not None:
        fd, kept = tempfile.mkstemp(prefix="apm-yml-before-install-", dir=str(manifest_path.parent))
        with os.fdopen(fd, "wb") as handle:
            handle.write(snapshot)
        line += f" Its previous content is kept at {printable_ascii_text(kept)}."
    if logger is not None:
        logger.warning(line)


def _kept_line(name: str) -> str:
    return (
        f"{name} changed while this command ran, so it was not restored and your save was "
        f"kept. Check that {name} declares what you want, then run the command again."
    )


def keep_user_save(manifest_path: Path, logger: Any) -> None:
    """Keep the save the user made of *manifest_path* while this command ran, and name it
    once: every later restore this command runs leaves it as the user wrote it (#6664)."""
    from apm_cli.install.manifest_journal import _KEPT_FOR_USER

    named = Path(os.path.abspath(manifest_path))
    if named in _KEPT_FOR_USER:
        return  # already kept and named (the commit point, or an earlier restore)
    _KEPT_FOR_USER.add(named)
    if logger is not None:
        logger.warning(_kept_line(named.name))
    else:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(_kept_line(named.name), symbol="warning")


def report_dropped(journal: Any, logger: Any) -> None:
    """The outcome line of a dropped staged apm.yml (#6664): restored only while the
    file still holds the bytes the attempt found. A save the user made meanwhile is
    kept and named; a re-pointed link keeps the prior bytes as recovery data (#5707)."""
    import base64

    from apm_cli.install.manifest_journal import (
        _KEPT_FOR_USER,
        _regular_or_none,
        manifest_link_identity,
    )

    journal.discard()
    path, record = journal.manifest_path, journal._record
    prior = base64.b64decode(record["prior"]) if record["prior"] is not None else None
    link, referent = manifest_link_identity(path)
    if link != record.get("link") or (link is not None and referent != record.get("resolved")):
        keep_unrestored_snapshot(path, prior, logger)
        _KEPT_FOR_USER.add(Path(os.path.abspath(path)))  # named once: no later restore
        return
    try:
        current = _regular_or_none(path)
    except OSError:
        current = None
    if current != prior:
        keep_user_save(path, logger)
    elif logger is not None:
        logger.progress("apm.yml restored to its previous state.")


def _owner_of(path: Any) -> Any:
    """The live install transaction (it holds the lifecycle lock) that owns *path*."""
    from apm_cli.install.manifest_journal import _OWNERS

    named = Path(os.path.abspath(path))
    for ref in reversed(_OWNERS):
        owner = ref()
        if owner is not None and Path(os.path.abspath(owner.manifest_path)) == named:
            return owner
    return None


def note_direct_write(path: Any) -> bool:
    """A writer is about to write apm.yml outside the journal: its owner stops treating a
    changed apm.yml as the user's (#6664). ``False``: the caller writes it, as before."""
    owner = _owner_of(path)
    if owner is not None:
        owner.manifest_written_directly = True
    return False


def kept_unjournaled_save(manifest_path: Path, snapshot: bytes, logger: Any) -> bool:
    """Whether the apm.yml a failed command never wrote holds the user's save (#6664).

    True, and the save is kept and named, when the live owner of *manifest_path*
    journaled nothing and no writer wrote it directly, yet its bytes differ from the
    *snapshot* the command started from: nobody but the user changed them.
    """
    from apm_cli.install.manifest_journal import _regular_or_none

    owner = _owner_of(manifest_path)
    if owner is None or getattr(owner, "manifest_written_directly", False):
        return False
    try:
        if _regular_or_none(manifest_path) == snapshot:
            return False
    except OSError:
        return False
    keep_user_save(manifest_path, logger)
    return True


def drop_staged_manifest(journal: ManifestJournal | None, logger: Any) -> bool:
    """Roll back an apm.yml this attempt only staged (#6383): it never reached disk.

    ``False`` when nothing was staged; the outcome names what is on disk (#6664)."""
    if journal is None or journal.staged is None:
        return False
    if journal._publishing:  # interrupted mid-publish: the caller restores apm.yml
        journal._forget_staged()
        return False
    report_dropped(journal, logger)  # discards the record, then names the outcome
    return True


_NAMED_RECORDS: set[str] = set()  # each record this process could not clean, named once


def redact_record(record: dict[str, Any]) -> None:
    """Every read of a record: no package word keeps a credential in memory (#7891).

    Never writes: the locked replay alone cleans the file (:func:`cleans_record_after`).
    """
    from apm_cli.utils.credential_rendering import holds_credential, recorded_package

    if any(holds_credential(word) for word in record["packages"]):
        record["packages"] = [recorded_package(word) for word in record["packages"]]


def cleans_record_after(replay: Callable[..., None]) -> Callable[..., None]:
    """*replay*, then clean the record it leaves, still under its lifecycle lock (#7891)."""

    @functools.wraps(replay)
    def run(workspace: Path, logger: Any, manifest: Path) -> None:
        try:
            replay(workspace, logger, manifest)
        finally:
            clean_record(Path(os.path.abspath(workspace)))

    return run


def clean_record(workspace: Path) -> None:
    """Drop from *workspace*'s record any credential a package argument carried (#7891).

    A record written by an earlier version keeps the arguments as typed. Unless a live
    install owns it, it is rewritten with ``<your-package>`` in their place; when it
    cannot be rewritten it is removed; when neither works, its path is named once so the
    user can delete it.
    """
    import json

    from apm_cli.install.locking import record_owner_alive
    from apm_cli.install.manifest_journal import _record_path, _remove, _write
    from apm_cli.utils.credential_rendering import holds_credential, recorded_package
    from apm_cli.utils.path_security import present, read_regular_file

    path = _record_path(workspace)
    try:
        if not present(path) or record_owner_alive(path):
            return
        record = json.loads(read_regular_file(path).decode("utf-8"))
        packages = record["packages"]
        if not any(holds_credential(str(word)) for word in packages):
            return
        record["packages"] = [recorded_package(str(word)) for word in packages]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return  # the replay reported a record it cannot read; nothing to clean here
    try:
        _write(path, record)
    except OSError:
        try:
            _remove(path)
        except OSError:
            if str(path) not in _NAMED_RECORDS:
                from apm_cli.utils.console import _rich_warning

                _NAMED_RECORDS.add(str(path))
                _rich_warning(
                    f"Could not rewrite or remove {path}, an install record an earlier "
                    "APM version wrote with the package arguments as typed. Delete it.",
                    symbol="warning",
                )
