"""Putting a failed or interrupted install's ``apm.yml`` back (#5707, #6398, #6649).

The restore is the one publisher of a snapshot over apm.yml, for both an in-process
rollback and a replayed record. It publishes only while apm.yml and the file it
restores are still the entries the caller's ownership check proved: a save landing
after that check stays, and the snapshot is kept beside it as recovery data.
"""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from apm_cli.utils.path_security import rename_in, unlink_in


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


def keep_unrestored_snapshot(manifest_path: Path, snapshot: bytes, logger: Any) -> None:
    """Keep *snapshot* beside the link, which now names another file: never restore through it."""
    fd, kept = tempfile.mkstemp(prefix="apm-yml-before-install-", dir=str(manifest_path.parent))
    with os.fdopen(fd, "wb") as handle:
        handle.write(snapshot)
    if logger is not None:
        from apm_cli.utils.diagnostics import printable_ascii_text

        logger.warning(
            f"{manifest_path.name} now links to a different file than when this install "
            f"started, so it was not restored. "
            f"Its previous content is kept at {printable_ascii_text(kept)}."
        )
