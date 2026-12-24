"""The project-local mark of an install whose journal is not settled yet (#6383).

An install writes its crash journals (the manifest record and the deploy store)
under APM home. Before it writes the first one, it creates this marker in the
workspace's ``apm_modules`` folder, durably. It removes the marker only once no
journal of that workspace is left. A reader stats the marker before it reads APM
home, so a clean project costs one stat and no APM-home path: ``apm list`` in CI
reads the project only (``list.ci_isolation``). A crash leaves the marker behind:
the reader then reads APM home, and the next install clears it.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.core.scope import UNFINISHED_MARKER, workspace_marked

MARKER = UNFINISHED_MARKER
# A marker lists a home line per APM home and a record per --root or linked install that
# named its folder: a few lines. Past these bounds it is refused, never read whole.
MARKER_BYTES = 256 * 1024
MARKER_RECORDS = 1024
marked = workspace_marked  # the one reader check lives with the scope paths (#6649)

# J2 (#6649): what this invocation knows of each folder's apm_modules, by absolute path:
# "linked" (a link), True (marked) or False. The lifecycle lock keeps other processes
# out, and mark()/clear() keep it current, so each folder is probed once per command.
_MEMO = "unfinished-marker-state"


def _known(workspace: Path) -> dict[str, Any] | None:
    from apm_cli.core.invocation_memo import invocation_memo

    return invocation_memo(_MEMO)


def _state(workspace: Path) -> Any:
    key, memo = os.path.abspath(workspace), _known(workspace)
    if memo is not None and key in memo:
        return memo[key]
    from apm_cli.utils.path_security import is_link_stat, status_or_none

    try:  # one probe of apm_modules, then one of the marker only where apm_modules is
        modules = status_or_none(marker_path(workspace).parent)
        if modules is None:
            state: Any = False
        elif is_link_stat(modules):
            state = "linked"
        else:
            state = status_or_none(marker_path(workspace)) is not None
            if memo is not None:
                memo[f"folder:{key}"] = True  # mark() need not probe apm_modules again
    except OSError:
        state = True  # it cannot be ruled out: treated as marked, never written through
    if memo is not None:
        memo[key] = state
    return state


def _note(workspace: Path, state: Any) -> None:
    memo = _known(workspace)
    if memo is not None:
        memo[os.path.abspath(workspace)] = state


def _linked_modules(workspace: Path) -> bool:
    return _state(workspace) == "linked"


# The ``apm_modules`` folders this process created for a marker: clear() removes such
# a folder again once it is empty, so a project that had none keeps none.
_CREATED: set[Path] = set()
# The markers this process wrote: any other marker clear() finds is a stopped run's.
_MARKED: set[Path] = set()


def _holds_only_marker(folder: Path) -> bool:
    """Whether *folder* (an existing ``apm_modules``) holds nothing but its marker.

    A run stopped between making the folder for its marker and removing it again
    leaves it so; the next install removes it as its own (#7262).
    """
    from apm_cli.utils.path_security import entries_named

    try:
        return [entry.name for entry in entries_named(folder, "")] == [MARKER]
    except OSError:
        return False


# Markers this process could not remove and already named (one [x] per marker).
_LEFT: set[Path] = set()


def marker_path(workspace: Path) -> Path:
    """Where *workspace*'s marker lives; ``apm_modules`` is never tracked."""
    return Path(os.path.abspath(workspace)) / "apm_modules" / MARKER


def mark(workspace: Path, record: Path | None = None) -> None:
    """Create *workspace*'s marker before any journal of it reaches APM home.

    *record* is a manifest record keyed by another folder (a ``--root`` source, or the
    folder a linked apm.yml names): the marker lists it, so this folder's readers and
    install still find it when its bytes cannot be read (#6649).

    The folder entries are flushed before the journal write: the parent's entry for
    every folder this call creates (``apm_modules``), then the file, then its entry
    in ``apm_modules``. A crash therefore never keeps a journal and loses its marker,
    and a flush that fails stops the journal from being written. Cost: one directory
    flush more per folder created (the first install), plus one per marker. A folder
    a stopped run left holding only its marker is this run's to remove (#7262); it is
    read once, and only when a marker was already there.
    """
    from apm_cli.install import read_set
    from apm_cli.utils.path_security import status_or_none

    if _linked_modules(workspace):
        return  # never written through a link: a linked apm_modules counts as marked
    path = marker_path(workspace)
    # A marker an earlier, stopped run left (#7262); never this run's own from a first mark.
    stale = _state(workspace) is True and path not in _MARKED
    _note(workspace, True)  # from here on a reader must take the full check
    known = _known(workspace) or {}
    missing, folder = [], path.parent
    while not known.get(f"folder:{path.parent.parent}") and status_or_none(folder) is None:
        missing.append(folder)
        folder = folder.parent
    try:
        if missing:
            read_set.creates(path.parent)  # clear() removes it again: the run leaves nothing
            path.parent.mkdir(parents=True)
            _CREATED.add(path.parent)
            for created in reversed(missing):  # each new folder's entry in its parent
                _fsync_dir(created.parent)
        else:  # resolution may have made apm_modules earlier in this run, unflushed
            if stale and _holds_only_marker(path.parent):  # the stopped run's folder
                _CREATED.add(path.parent)
            _fsync_dir(path.parent.parent)
        _MARKED.add(path)
        _write_marker(path, record)
    except BaseException:  # stopped (or failed) before the marker is durable (#7262)
        if missing:  # the folder this call made goes again; it holds nothing else yet
            _CREATED.discard(path.parent)
            with contextlib.suppress(OSError):
                _unlink_marker(path)
            with contextlib.suppress(OSError):
                path.parent.rmdir()
        raise


def _write_marker(path: Path, record: Path | None) -> None:
    """Append this install's lines to the marker at *path*, durably (see :func:`mark`)."""
    from apm_cli.install import read_set
    from apm_cli.utils.path_security import folder_without_links

    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    read_set.creates(path)  # a no-op re-pass marks and clears: it leaves nothing (#6649)
    # apm_modules held open without following a link, through the write and its flush.
    with (
        folder_without_links(path.parent.parent, path.parent) as held,  # a link: ELOOP
        read_set.holding(held, path.parent),
    ):
        if held is None:  # no folder handle (Windows): the marker itself is never a link
            _refuse_linked_marker(path)
        fd = os.open(  # sealed-source-exempt: writes the install's own crash marker
            path if held is None else MARKER, flags, 0o644, dir_fd=held
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):  # a FIFO or device planted there
                raise OSError(errno.EINVAL, "an install marker must be a regular file", str(path))
            if opened.st_nlink > 1:  # a hard link: a write would land in the other file too
                raise OSError(errno.EMLINK, "an install marker is never hard-linked", str(path))
            if held is None:  # the entry is still the file opened, not one swapped in since
                _refuse_linked_marker(path, opened)
            # Its own lines, written whole: a short write never tears them, and a kill's
            # unterminated tail never swallows them (#6649). The APM home whose journals
            # the marker guards is always named, so another home's settle keeps it.
            text = f"\n{_home_line()}\n"
            if record is not None:
                text += f"{os.path.abspath(record)}\n"
            line = memoryview(text.encode())
            while line:
                wrote = os.write(fd, line)
                if not wrote:
                    raise OSError(errno.EIO, "the install marker took no bytes", str(path))
                line = line[wrote:]
            os.fsync(fd)
        finally:
            os.close(fd)
        if held is None:
            _fsync_dir(path.parent)
        else:
            _fsync_fd(held)


def mark_record_folders(workspace: Path, manifest: Path, record: dict, path: Path) -> None:
    """Mark each folder a manifest record names, before the record is written (#6383):
    its workspace, its apm.yml's folder and the folder a linked apm.yml names. Every
    folder but the workspace lists the record at *path* (#6649)."""
    named = Path(record["resolved"]).parent
    for folder in dict.fromkeys([workspace, manifest.parent, named]):
        mark(folder, None if folder == workspace else path)


def _refuse_linked_marker(path: Path, opened: os.stat_result | None = None) -> None:
    """The path fallback's own no-follow (#6649): refuse a marker that is a link or a
    junction, and after the open, one that is no longer the file *opened*."""
    from apm_cli.utils.path_security import is_link_stat, status_or_none

    checked = status_or_none(path)
    if checked is not None and is_link_stat(checked):
        raise OSError(errno.ELOOP, "an install marker is never a link", str(path))
    if opened is not None and (
        checked is None or (checked.st_dev, checked.st_ino) != (opened.st_dev, opened.st_ino)
    ):
        raise OSError(errno.ELOOP, "the install marker changed while it was opened", str(path))


def listed(workspace: Path) -> list[Path]:
    """The records *workspace*'s marker lists (see :func:`mark`); read only once marked,
    never through a link, and only names inside APM home's record store (#6649).
    Only a missing marker lists nothing: any other read failure raises."""
    from apm_cli.install.manifest_journal import is_record_path
    from apm_cli.utils.path_security import read_regular_file

    if _linked_modules(workspace):
        return []  # never read through a link: the full check covers it (#6649)
    try:
        raw = read_regular_file(marker_path(workspace), limit=MARKER_BYTES)
    except FileNotFoundError:
        return []
    lines = [line for line in dict.fromkeys(raw.decode("utf-8", "replace").splitlines()) if line]
    records = [Path(line) for line in lines if is_record_path(line)]  # the raw spelling
    if len(records) > MARKER_RECORDS:  # refused like any marker that cannot be read
        raise OSError(
            errno.EFBIG, f"more than {MARKER_RECORDS} records", str(marker_path(workspace))
        )
    return records


def listed_records(workspace: Path) -> list[tuple[Path, BaseException | None]]:
    """Each record *workspace*'s marker lists that still exists, with why it cannot be
    inspected (``None`` when it can): its install has not settled (#6649)."""
    from apm_cli.install.manifest_journal import _load, manifest_record_path
    from apm_cli.utils.path_security import read_regular_file, status_or_none

    try:
        names = listed(workspace)
    except OSError as exc:  # a marker that cannot be read (a link): fail closed (#6649)
        return [(marker_path(workspace), exc)]
    found: list[tuple[Path, BaseException | None]] = []
    for path in names:
        try:
            if status_or_none(path) is None:
                continue  # proven absent: settled
        except OSError as exc:  # it cannot be probed (an unsearchable store): evidence
            found.append((path, exc))
            continue
        try:
            record = json.loads(read_regular_file(path).decode("utf-8"))
            declared = record.get("workspace") if isinstance(record, dict) else None
            keyed = os.path.abspath(manifest_record_path(Path(str(declared))))
            if isinstance(declared, str) and keyed != os.path.abspath(path):
                raise MisplacedRecord("it names another workspace than the one it is kept for")
            # The record validator replay uses: a schema it cannot use names no apm.yml.
            _load(path, Path(str(declared or "")))
        except FileNotFoundError:
            continue  # its install removed it after the existence check: settled
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:  # a torn write
            found.append((path, exc))
        except (UnsupportedRecord, MisplacedRecord) as exc:  # refused and kept, never torn
            found.append((path, exc))
        except (ValueError, KeyError, TypeError) as exc:  # parses, but no record replay uses
            found.append((path, InvalidRecord(str(exc))))
        except (OSError, RecursionError) as exc:  # a link, a FIFO, EACCES, nested too deep
            found.append((path, exc))
        else:
            found.append((path, None))
    return found


class InvalidRecord(ValueError):
    """A listed record that parses but is no record replay can use (``{}``, a schema gap)."""


class UnsupportedRecord(ValueError):
    """A record stamped with a format or version this APM does not read: a newer APM wrote
    it, so it is never torn and always refused (#6649)."""


class MisplacedRecord(ValueError):
    """A listed record whose declared workspace keys another record path: replay from the
    workspace it is kept for refuses it, so it is refused and kept, never torn (#6649)."""


# Why a listed record is torn: it names no apm.yml any more, so install sets it aside.
TORN = (json.JSONDecodeError, UnicodeDecodeError, InvalidRecord)


def record_kind(path: Path) -> str | None:
    """What a record path holds when it is no regular file, so its refusal says (#6649).
    A link target is anyone's text: it is shown as printable ASCII, on one line."""
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.path_security import status_or_none

    try:
        status = status_or_none(path)
        if status is None:
            return None
        mode = status.st_mode
        if stat.S_ISLNK(mode):
            return f"it is a link to {printable_ascii_text(os.readlink(path))}"
    except OSError:
        return None
    if stat.S_ISFIFO(mode):
        return "it is a FIFO"
    return None if stat.S_ISREG(mode) else "it is not a regular file"


def refused_record(path: Path, exc: BaseException) -> str:
    """What the reader and the installer both say of a record replay refuses (#6649): the
    record, what it is, and the way out."""
    if isinstance(exc, UnsupportedRecord):  # plain words, no command (#6636)
        return (
            f"An interrupted install left a manifest record APM cannot read: {path}: it was "
            "written by a newer version of APM; upgrade APM to a release that reads it, then "
            "run the command again."
        )
    return (
        "An interrupted install left a manifest record APM cannot read "
        f"({record_kind(path) or exc}): {path}. Check that apm.yml declares what you want, "
        f"fix the record's permissions or delete {path}, then run the command again."
    )


def replay_listed(workspace: Path, logger: Any) -> None:
    """What an install of *workspace* does with the records its marker lists (#6649): a
    torn one is set aside; one it cannot inspect stops it with the reader's own refusal."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    for path, exc in listed_records(workspace):
        if isinstance(exc, TORN):
            set_aside(path, logger)
        elif exc is not None:
            if logger is not None:
                logger.error(refused_record(path, exc), soft_wrap=True)
            raise InstallFailureAlreadyRendered(f"unreadable manifest record {path}") from None


def torn_records(workspace: Path) -> list[Path]:
    """The listed records that are torn (:data:`TORN`), never a trust failure (#6649)."""
    return [path for path, exc in listed_records(workspace) if isinstance(exc, TORN)]


def clear(workspace: Path, journals_left: Callable[[], bool]) -> None:
    """Remove *workspace*'s marker once *journals_left* finds none of its journals.

    Two journals of one install (the record and the deploy store) settle one
    after the other: the first leaves the marker for the second. An ``apm_modules``
    folder the marker created is removed too, when it is empty.
    """
    if journals_left() or not _removals_flushed():
        return  # a marker kept for nothing costs a reader one APM-home read, no more
    try:
        if _linked_modules(workspace):
            return  # nothing was written through the link (#6649)
    except OSError:
        return  # apm_modules cannot be inspected: never act on it
    from apm_cli.utils.path_security import present

    path = marker_path(workspace)
    # A marker no run of this process wrote is a stopped run's (#7262): a folder
    # holding only it is that run's, which it would have removed.
    created = path.parent in _CREATED or (path not in _MARKED and _holds_only_marker(path.parent))
    gone = False
    try:
        try:
            if _other_homes_kept(path):
                return  # another APM home's journals may be left: its readers stay gated
            _unlink_marker(path)
            gone = True
            _note(workspace, False)
        except FileNotFoundError:
            gone = True
            _note(workspace, False)
        except OSError as exc:  # through a link it is another folder's marker (#6649)
            from apm_cli.utils.console import _rich_error

            if path not in _LEFT:  # both journals of one install settle here: named once
                _LEFT.add(path)
                _rich_error(f"APM left the install marker {path} in place: {exc}", symbol="error")
            return
    finally:
        # Stopped between the unlink and here, the folder still goes (#7262).
        if created and (gone or (sys.exc_info()[0] is not None and not present(path))):
            _CREATED.discard(path.parent)
            with contextlib.suppress(OSError):
                path.parent.rmdir()  # only when empty; never a folder no run of APM made
                memo = _known(workspace)
                if memo is not None:  # a later mark() makes the folder again
                    memo.pop(f"folder:{os.path.abspath(workspace)}", None)


def settle(workspace: Path, manifest: Path, referent: str | None = None) -> None:
    """Unmark *workspace* and *manifest*'s folder once no journal of theirs is left.

    A record settles here, and so does replay: a crash after both journals settled
    leaves a marker with nothing behind it, which the next install entry clears. Each
    folder keeps its marker while its own evidence is left: its record, a record naming
    its ``apm.yml`` (a ``--root`` install from it), its own deploy store, or a record
    its marker lists (#6383). Cost (#6649 J2): a folder with no marker is passed over
    on what this command already knows of it (one or two lstats the first time); a
    marked one lists APM home's journal folder once and reads a record or a store only
    when one is there.
    """
    from apm_cli.core.scope import get_apm_home
    from apm_cli.install.journal_modes import workspace_stores_left
    from apm_cli.install.manifest_journal import _PREFIX, _record_path, workspaces_naming
    from apm_cli.utils.path_security import entries_named, is_link_stat, status_or_none

    workspace = Path(os.path.abspath(workspace))
    manifest = Path(os.path.abspath(manifest))
    snapshots = get_apm_home() / "install-snapshots"

    listing: list[list[Path]] = []  # APM home's journal folder, listed once per settle

    def journals_left(folder: Path) -> bool:
        try:
            if not listing:
                listing.append(entries_named(snapshots, ""))
        except OSError:
            return True  # an unlistable journal folder: the marker stays (fail closed)
        left = listing[0]
        records = [p for p in left if p.name.startswith(_PREFIX) and p.name.endswith(".json")]
        stores = [p for p in left if p.name.startswith("deploy-")]
        return (
            _record_path(folder).name in {p.name for p in records}
            or workspace_stores_left(snapshots, folder, stores)
            or bool(workspaces_naming(folder / manifest.name, [folder], records))
            or bool(listed_records(folder))  # every record its marker lists, until gone
        )

    folders = [workspace, manifest.parent]
    if referent:
        folders.append(Path(referent).parent)
    else:  # the folder a linked apm.yml names now; no realpath for a plain file (J2)
        memo, key = _known(manifest), f"link:{manifest}"
        linked = memo.get(key) if memo is not None else None
        if linked is None:
            with contextlib.suppress(OSError):
                status = status_or_none(manifest)
                linked = status is not None and is_link_stat(status)
            if memo is not None and linked is not None:
                memo[key] = linked  # one probe per apm.yml per command
        if linked:
            folders.append(Path(os.path.realpath(manifest)).parent)
    for folder in dict.fromkeys(folders):
        if _state(folder) is True:  # unmarked or linked: nothing of it to clear
            clear(folder, lambda folder=folder: journals_left(folder))


_HOME = "home:"


def _home_line() -> str:
    from apm_cli.core.scope import get_apm_home

    return f"{_HOME}{os.path.abspath(get_apm_home())}"


def _other_homes_kept(path: Path) -> bool:
    """Whether *path* still guards another APM home's journals (#6342 review): this home's
    entry is dropped (one atomic replace) and the marker is kept. A marker naming no
    home (an older APM's) or only this one is the caller's to remove."""
    from apm_cli.install import read_set
    from apm_cli.utils.path_security import folder_without_links, read_regular_file, rename_in

    raw = read_regular_file(path, limit=MARKER_BYTES)  # sealed-source-exempt: own marker
    lines = raw.decode("utf-8", errors="replace").splitlines()
    mine = _home_line()
    if not {line for line in lines if line.startswith(_HOME)} - {mine}:
        return False
    kept = "".join(f"{line}\n" for line in lines if line and line != mine).encode()
    staged = path.with_name(f"{MARKER}.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with (
        folder_without_links(path.parent.parent, path.parent) as held,
        read_set.holding(held, path.parent),
    ):
        fd = os.open(  # sealed-source-exempt: rewrites the install's own crash marker
            staged if held is None else staged.name, flags, 0o644, dir_fd=held
        )
        try:
            view = memoryview(kept)
            while view:
                wrote = os.write(fd, view)
                if not wrote:
                    raise OSError(errno.EIO, "the install marker took no bytes", str(path))
                view = view[wrote:]
            os.fsync(fd)
        finally:
            os.close(fd)
        rename_in(held, staged, path)
        if held is None:
            _fsync_dir(path.parent)
        else:
            _fsync_fd(held)
    return True


def _unlink_marker(path: Path) -> None:
    """Remove the marker at *path* by name in ``apm_modules``, never through a link."""
    from apm_cli.install import read_set
    from apm_cli.utils.path_security import folder_without_links, unlink_in

    with (
        folder_without_links(path.parent.parent, path.parent) as folder,
        read_set.holding(folder, path.parent),
    ):
        unlink_in(folder, path)


def set_aside(path: Path, logger: Any) -> None:
    """Keep a record whose bytes do not decode or parse beside it, never deleted (#6649).

    Only a torn write gets here; every other unreadable record stays a refusal. It is
    renamed by name in the record store opened without following a link, so a store
    swapped for a link is refused with the reader's own words and nothing moves.
    """
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.locking import release_record_owner
    from apm_cli.install.manifest_journal import _abandon_in_process
    from apm_cli.utils.path_security import folder_without_links, rename_in, status_or_none

    _abandon_in_process(path)
    kept, n = path.with_name(f"{path.name}.unreadable"), 0
    try:
        while status_or_none(kept) is not None:
            n += 1
            kept = path.with_name(f"{path.name}.unreadable-{n}")
        with folder_without_links(path.parent.parent, path.parent) as store:
            rename_in(store, path, kept)
    except OSError as exc:  # a linked or unsearchable store: refused, nothing moved
        if logger is not None:
            logger.error(refused_record(path, exc), soft_wrap=True)
        raise InstallFailureAlreadyRendered(f"unreadable manifest record {path}") from None
    release_record_owner(path)
    if logger is not None:
        logger.warning(
            f"An interrupted install left a record APM cannot parse, kept at {kept}. Its "
            "change is not recovered: this install applies only what apm.yml declares now; "
            "run the interrupted command again if apm.yml lacks it."
        )


def _removals_flushed() -> bool:
    """Flush APM home's journal folder, then its entry, so no journal removed before the
    marker comes back after a crash: the marker may go only once that is on disk.
    Cost: two directory flushes per settled install."""
    from apm_cli.core.scope import get_apm_home

    snapshots = get_apm_home() / "install-snapshots"
    try:
        for folder in (snapshots, snapshots.parent):  # a removed snapshots folder: its parent
            if folder.is_dir():
                _fsync_dir(folder)
    except OSError:
        return False
    return True


# A filesystem that cannot flush a directory says so; any other error is real.
_UNSUPPORTED = {errno.EINVAL, getattr(errno, "ENOTSUP", errno.EINVAL)}
_UNSUPPORTED.add(getattr(errno, "EOPNOTSUPP", errno.EINVAL))


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return  # Windows has no directory handle to flush; NTFS journals the entry
    fd = os.open(folder, os.O_RDONLY)  # sealed-source-exempt: a folder handle to flush
    try:
        _fsync_fd(fd)
    finally:
        os.close(fd)


def _fsync_fd(fd: int) -> None:
    """Flush the open folder *fd*; a filesystem that cannot flush a folder says so."""
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
