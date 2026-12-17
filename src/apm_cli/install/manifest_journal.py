"""Crash recovery of the ``apm.yml`` an ``apm install <package>`` changed (#5454).

``apm install ./vendor/new`` writes the new entry to ``apm.yml`` before its
lockfile commits. :class:`~apm_cli.install.transaction.InstallTransaction`
restores the manifest in process on a failure or an interrupt, but a process
killed in between (SIGKILL, OOM, power loss) left ``apm.yml`` declaring a
package the lock has no row for, and ``apm install --frozen`` refused it.

Before the attempt changes ``apm.yml`` the transaction writes one record per
workspace under the APM home ``install-snapshots`` directory: the prior bytes
(or that there were none), the lockfile on disk, the hash of each manifest the
attempt wrote (a seal), and the lockfile it is about to commit (a mark). The
record is dropped once that lockfile is on disk or the transaction ends in
process. Every writer of that ``apm.yml`` names the bytes it is about to
publish first (:func:`expect_manifest_text`), so a kill between the write and
its seal still replays, and publishes them atomically, so a kill never
leaves a partial apm.yml (:func:`publish_journaled_manifest`). The next install entry, under the lifecycle lock and before it reads
the manifest, replays a record a killed process left
(:func:`replay_abandoned_manifest`): while the lockfile is the one the killed
install found and ``apm.yml`` holds bytes it wrote, the prior manifest is put
back atomically; anything else is kept and named.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import shlex
import weakref
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from apm_cli.utils.path_security import (
    NotRegularFileError,
    folder_without_links,
    present,
    read_regular_or_none,
    unlink_in,
)

_FORMAT = "apm-manifest-journal"
_VERSION = 1
_PREFIX = "manifest-"
_HEX = "0123456789abcdef"  # a record key: _record_path's lowercase sha256 prefix
_NAMES = ("apm.yml", "apm.yaml")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _record_path(workspace: Path) -> Path:
    from apm_cli.core.scope import get_apm_home

    key = _digest(str(Path(os.path.abspath(workspace))).encode("utf-8"))[:32]
    return get_apm_home() / "install-snapshots" / f"{_PREFIX}{key}.json"


def manifest_record_path(workspace: Path) -> Path:
    """Where the install record of *workspace* lives, whether or not one exists."""
    return _record_path(workspace)


def workspaces_naming(
    manifest: Path,
    unlistable: list[Path] | None = None,
    records: list[Path] | None = None,
    unreadable: list[Path] | None = None,
) -> list[Path]:
    """The workspaces of records naming *manifest* as the apm.yml they wrote (#6383): a
    ``--root D`` install from S keys its record by D but writes S/apm.yml. A store that
    cannot be listed raises, or returns *unlistable* when given (#6649). *records*, when
    given, is the store's listing a caller already made: no second listing (J2). Each
    record that cannot be read is appended to *unreadable*, when given: it may name it."""
    from apm_cli.utils.path_security import entries_named, read_regular_file

    try:
        if records is None:
            records = entries_named(_record_path(Path(".")).parent, _PREFIX, ".json")
    except OSError:
        if unlistable is None:
            raise
        return unlistable
    if not records:
        return []  # no record: no realpath either (J2)
    target, found = os.path.realpath(manifest), []
    for path in records:
        try:
            record = json.loads(read_regular_file(path).decode("utf-8"))  # no FIFO, no link
            # The apm.yml it names now, or the file it wrote through a link (#6649).
            named = {os.path.realpath(record["manifest"]), record.get("resolved")}
            workspace = Path(record["workspace"])
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            if unreadable is not None:
                unreadable.append(path)
            continue  # another project's record this one cannot read: not this one's
        if target in named:
            found.append(workspace)
    return found


def is_record_path(path: Path | str) -> bool:
    """Whether *path* is exactly a record's canonical name in APM home's store (#6649)."""
    raw = str(path)
    path, key = Path(os.path.abspath(raw)), Path(raw).name[len(_PREFIX) : -len(".json")]
    store = Path(os.path.abspath(_record_path(Path(".")).parent))
    named = path.name == f"{_PREFIX}{key}.json" and len(key) == 32  # _record_path's shape
    return raw == str(path) and path.parent == store and named and set(key) <= set(_HEX)


def _write(path: Path, record: dict[str, Any], *, own: bool = False) -> None:
    """Write *record*; *own* first takes its owner lock, so a reader sees its owner live."""
    from apm_cli.install.journal_modes import private_dir
    from apm_cli.utils.atomic_io import atomic_write_text

    private_dir(path.parent)
    if own:
        from apm_cli.install.locking import hold_record_owner

        hold_record_owner(path)
    atomic_write_text(path, json.dumps(record, sort_keys=True), new_file_mode=0o600)


def _abandon_in_process(path: Path) -> None:
    """This process journals the record at *path* no longer: no overlay or companion stays."""
    global _ACTIVE
    if _ACTIVE is not None and _ACTIVE.path == path:
        _ACTIVE._forget_staged()
        _ACTIVE = None


def continue_remedy(user_scope: bool) -> Any:
    """The one remedy a reader prints for an unfinished install, in the scope replaying it."""
    from apm_cli.core.remediation import INTERRUPTED_ADD_ORPHANED

    return INTERRUPTED_ADD_ORPHANED.with_command("apm install -g" if user_scope else "apm install")


def _retire(path: Path, record: dict[str, Any]) -> None:
    """Drop a record replay settled and unmark the folders it named (#6649, --root)."""
    _remove(path)
    settle_marker(Path(record["workspace"]), Path(record["manifest"]), record.get("resolved"))


def _remove(path: Path) -> None:
    """Delete the record and, like a discarded deploy journal, its parent once empty."""
    from apm_cli.install import read_set
    from apm_cli.install.locking import release_record_owner
    from apm_cli.utils.realpath_win import release_held

    _abandon_in_process(path)
    with (
        contextlib.suppress(FileNotFoundError),
        folder_without_links(path.parent.parent, path.parent) as store,
        read_set.holding(store, path.parent),  # judged by the path it names (#6649)
    ):
        unlink_in(store, path)  # never through a linked store (#6649)
    release_record_owner(path)
    with contextlib.suppress(OSError):
        release_held(path.parent)
        path.parent.rmdir()


def _lock_identity(workspace: Path) -> str | None:
    """The identity of the lockfile on disk, read as install reads it (legacy ``apm.lock`` too)."""
    from apm_cli.deps.lockfile import resolve_lockfile_path_for_read
    from apm_cli.deps.lockfile_regular import read_lockfile_text
    from apm_cli.install.deploy_snapshot import lockfile_identity

    try:
        path = resolve_lockfile_path_for_read(workspace, read_only=True)
        return lockfile_identity(read_lockfile_text(path))
    except (OSError, UnicodeDecodeError):
        return None


_WINDOWS_SPECIAL = frozenset(" \t\"&|^%$<>()!;,'`@{}")


def _windows_word(word: str) -> str:
    """Double-quote a word cmd or PowerShell would split or interpret; keep backslashes."""
    if word and not _WINDOWS_SPECIAL.intersection(word):
        return word
    return '"' + word.replace('"', '""') + '"'


def shell_words(words: list[str], *, windows: bool | None = None) -> str:
    """*words* as one command line for this platform's shell (*windows* overrides it)."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    # The record is data on disk: never echo control or ANSI bytes to the terminal.
    safe = [printable_ascii_text(w) for w in words]
    if os.name == "nt" if windows is None else windows:
        return " ".join(_windows_word(w) for w in safe)
    return " ".join(shlex.quote(w) for w in safe)


def retry_options(
    *, user_scope: bool, dev: bool, skills: Any = (), target: Any = None, root: Any = None
) -> tuple[list[str], list[str]]:
    """The ``apm install`` options that repeat an add, and those only a bootstrap needs.

    The scope options (``--global``, ``--root DIR``) come first: the kept-manifest
    advice repeats only those.
    """
    options = _scope_options(user_scope=user_scope, root=root) + (["--dev"] if dev else [])
    for skill in skills or ():
        options += ["--skill", str(skill)]
    if isinstance(target, list | tuple):
        target = ",".join(str(t) for t in target)
    return options, (["--target", str(target)] if target else [])


def _scope_options(*, user_scope: bool, root: Any) -> list[str]:
    return (["--global"] if user_scope else []) + (["--root", str(root)] if root else [])


def _scope_prefix(options: list[str]) -> list[str]:
    """The leading scope options (``--global``, ``--root DIR``) of a recorded option list."""
    prefix, rest = [], list(options)
    while rest and rest[0] in ("--global", "--root"):
        width = 1 if rest[0] == "--global" else 2
        prefix, rest = prefix + rest[:width], rest[width:]
    return prefix


_ACTIVE: ManifestJournal | None = None
# The command a later write-through journal repeats in its replay advice (#5676).
_COMMAND: ContextVar[tuple[str, tuple[str, ...], tuple[str, ...]]] = ContextVar(
    "apm_manifest_journal_command", default=("update", (), ())
)


@contextlib.contextmanager
def journaled_command(command: str, packages: Any, options: Any) -> Iterator[None]:
    """Name the command, packages and scope options a write-through journal records."""
    token = _COMMAND.set((command, tuple(packages), tuple(options)))
    try:
        yield
    finally:
        _COMMAND.reset(token)


def journaled_command_args() -> tuple[str, list[str], list[str]]:
    command, packages, options = _COMMAND.get()
    return command, list(packages), list(options)


def publish_journaled_manifest(path: Path, data: Any) -> bool:
    """Write round-trip YAML *data* to the journaled apm.yml *path*, atomically.

    Returns ``False`` when no install journals *path*: the caller writes it
    as before. Otherwise the bytes are named first, then published with
    ``os.replace``, so a kill never leaves a partial apm.yml (#5454).
    """
    journal = _ACTIVE
    if journal is None or Path(os.path.abspath(path)) != journal.manifest_path:
        from apm_cli.install.manifest_restore import note_direct_write

        return note_direct_write(path)  # the caller writes it: its owner knows (#6664)
    from apm_cli.utils.yaml_io import yaml_roundtrip_for

    journal.publish(yaml_roundtrip_for(path, data))
    return True


class ManifestJournal:
    """The pre-install ``apm.yml`` of one attempt, kept on disk until its lock commits."""

    def __init__(
        self,
        manifest_path: Path,
        workspace: Path,
        prior: bytes | None,
        packages: list[str],
        options: tuple[list[str], list[str]] = ([], []),
        command: str = "install",
    ) -> None:
        global _ACTIVE

        self.manifest_path = Path(os.path.abspath(manifest_path))
        self.workspace = Path(os.path.abspath(workspace))
        self.path = _record_path(self.workspace)
        self._record: dict[str, Any] = {
            "format": _FORMAT,
            "version": _VERSION,
            "workspace": str(self.workspace),
            "manifest": str(self.manifest_path),
            "prior": base64.b64encode(prior).decode("ascii") if prior is not None else None,
            "lock": _lock_identity(self.workspace),
            "written": [],
            "commit": None,
            "packages": list(packages),
            "command": command,  # the one replay advice repeats: install or update (#5676)
            "options": list(options[0]),
            "bootstrap_options": list(options[1]),
            # A symlinked apm.yml: the link text and the file it names (#5454).
            "link": _link_text(self.manifest_path),
            "resolved": str(_resolved(self.manifest_path)),
        }
        self.staged: tuple[Path, str, bool] | None = None  # (path, text, exact) at the commit
        self._publishing = False  # the staged apm.yml may already be on disk (an interrupt)
        if not any(ref() is not None for ref in _OWNERS):
            forget_invocation_state()  # a new attempt: nothing an earlier one kept applies
        _JOURNALED.add(self.manifest_path)  # a restore of it puts back only our bytes
        self._begun = False  # QL: no record (or marker) before the first write it names
        _ACTIVE = self

    def _persist(self) -> None:
        if not self._begun:  # marked first: a reader stats it before the record (#6383)
            from apm_cli.install.unfinished_marker import mark_record_folders

            mark_record_folders(self.workspace, self.manifest_path, self._record, self.path)
        _write(self.path, self._record, own=not self._begun)
        self._begun = True

    def _add(self, digests: list[str]) -> None:
        new = [d for d in digests if d not in self._record["written"]]
        if new:
            self._record["written"].extend(new)
            self._persist()

    def expect(self, text: str) -> None:
        """Record the bytes a write is about to publish, as LF or platform newlines."""
        lf = text.replace("\r\n", "\n")
        named = [
            _digest(v.encode("utf-8")) for v in dict.fromkeys((lf, lf.replace("\n", os.linesep)))
        ]
        self._add(named)

    def publish(self, text: str, *, exact: bool = False) -> None:
        """Name *text* and stage it for the commit point; this command reads it in place (#6383).

        ``apm.yml`` keeps its bytes on disk until :func:`publish_staged_manifest`
        writes *text* there just before the lockfile, so a kill before that leaves
        it as it was. A bootstrap (no prior ``apm.yml``) writes it now. *exact*
        keeps *text*'s line endings byte for byte (a CRLF apm.yml stays CRLF).
        """
        self.expect(text)
        if exact:
            self._add([_digest(text.encode("utf-8"))])
        if self._record["prior"] is None:
            _write_manifest(self.manifest_path, text, exact)
            return
        from apm_cli.deps.lockfile_write_authority import publish_with_lockfile

        target = _resolved(self.manifest_path)
        self.staged = (target, text, exact)
        _STAGED[target] = (text if exact else text.replace("\r\n", "\n")).encode("utf-8")
        _forget_manifest_reads()
        publish_with_lockfile(self._publish_staged)

    def _publish_staged(self) -> None:
        publish_staged_manifest(self)

    def seal(self) -> None:
        """Record the manifest this attempt staged, so replay may undo exactly it.

        Never the bytes on disk: this attempt names what it writes before writing
        it, so unnamed bytes there are the user's and no restore may claim them.
        """
        data = _STAGED.get(self.staged[0]) if self.staged else None
        if data is not None:
            self._add([_digest(data)])

    def mark_commit(self, lockfile_identity: str) -> None:
        """Name the lockfile that just committed, once on disk: a kill after this settles.

        Never before the write: deploys and the apm.yml publish precede the lockfile, so
        a kill between them and the write is neither the pre- nor the converged state
        (the #6398 crash law). Replay trusts the name only while that lockfile is on disk.
        """
        self.seal()
        self._record["commit"] = lockfile_identity
        self._persist()

    def _forget_staged(self) -> None:
        """Drop the staged apm.yml and its lockfile companion: it will never be published."""
        if self.staged is not None:
            from apm_cli.deps.lockfile_write_authority import forget_lockfile_companion

            forget_lockfile_companion(self._publish_staged)
            _STAGED.pop(self.staged[0], None)  # the overlay first: an interrupt here retries
            _forget_manifest_reads()
            self.staged = None

    def discard(self) -> None:
        self._forget_staged()
        if self._begun:
            _remove(self.path)
        settle_marker(self.workspace, self.manifest_path, self._record["resolved"])


def settle_marker(workspace: Path, manifest: Path, referent: str | None = None) -> None:
    """Unmark the folders an install named once none of their journals is left (#6383)."""
    from apm_cli.install.unfinished_marker import settle

    settle(workspace, manifest, referent)


# The apm.yml an install staged for its commit point, by path: this process reads it (#6383).
_STAGED: dict[Path, bytes] = {}


def staged_manifest_bytes(path: Any) -> bytes | None:
    """The bytes staged for the ``apm.yml`` at *path* this command, else ``None``."""
    if not _STAGED:
        return None
    return _STAGED.get(_resolved(Path(os.path.abspath(path))))


def publish_staged_manifest(journal: ManifestJournal) -> None:
    """Write the staged apm.yml to disk at the commit point, just before the lockfile (#6383)."""
    staged = journal.staged
    if staged is not None:
        from apm_cli.install.errors import InstallFailureAlreadyRendered

        _refuse_if_edited(journal, staged[0])
        journal._publishing = True  # an interrupt from here on may land after the rename

        def still_ours() -> bool:  # checked again with the temp file complete, at the rename
            _refuse_if_edited(journal, staged[0])
            return True

        try:  # a failed write keeps the overlay, so a rollback drops it
            _write_manifest(*staged, before_publish=still_ours)
        except (OSError, InstallFailureAlreadyRendered):
            journal._publishing = False  # the rename never happened: apm.yml holds its bytes
            raise
        _STAGED.pop(staged[0], None)  # before the reference: an interrupt leaves it to drop
        _forget_manifest_reads()
        journal.staged = None


def _refuse_if_edited(journal: ManifestJournal, target: Path) -> None:
    """Never overwrite an ``apm.yml`` edited while this install ran (#6467).

    The staged bytes replace the file only while it still holds the bytes, and
    the link, this install read at its start. Otherwise the install stops with
    the overlay still staged, so its rollback drops it and keeps the user's file.
    """
    from apm_cli.utils.path_security import read_regular_file

    record = journal._record
    try:  # never blocking, never through a link: anything else is an edit (#6649)
        current = read_regular_file(target)
    except OSError:
        current = None
    prior = base64.b64decode(record["prior"])
    path = journal.manifest_path
    if current == prior and (_link_text(path), str(_resolved(path))) == (
        record["link"],
        record["resolved"],
    ):
        return
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.utils.console import _rich_error

    _rich_error(
        f"{path.name} changed while this install ran: your edits are kept and the install"
        f" was rolled back. Run '{_interrupted(record)}' again to apply it to the edited file.",
        symbol="error",
    )
    # No restore of this command writes over it either, whatever link now names it.
    _KEPT_FOR_USER.update({target, path, _resolved(path)})
    raise InstallFailureAlreadyRendered(f"{path.name} changed during the install")


# The apm.yml files a commit point refused to replace because the user edited them
# (#6467): every restore this command runs afterwards leaves them as the user wrote them.
_KEPT_FOR_USER: set[Path] = set()


def user_edit_kept(path: Any) -> bool:
    """Whether this command's commit point kept the user's edit of the apm.yml at *path*."""
    named = Path(os.path.abspath(path))
    return named in _KEPT_FOR_USER or _resolved(named) in _KEPT_FOR_USER


def restore_overwrites_user(path: Any) -> bool:
    """Whether an in-process restore of the ``apm.yml`` at *path* would replace user bytes.

    True for an edit a commit point kept, and for an apm.yml this command journaled
    whose bytes on disk (through whatever link now names them) are not ones this
    command wrote: the user edited or relinked it meanwhile (#6467; replay uses its record).
    Only a missing file may be restored unproven: one that cannot be read is kept, and
    named, since nothing proves its bytes are this command's (#6649).
    """
    from apm_cli.utils.atomic_io import published_status  # the write token's own source

    named = Path(os.path.abspath(path))
    if user_edit_kept(named):
        return True
    if named not in _JOURNALED:
        return False  # not journaled here: the caller's own restore stands
    try:
        current = published_status(_resolved(named))
        wrote = _WRITTEN.get(_write_token(current))  # equal bytes alone prove nothing
        if wrote is None:
            return True  # identity decides: not a file this command wrote
        # Identity is inconclusive inside one change-time tick: the hash of the bytes this
        # write produced decides; a save of different bytes, same size included, is the
        # user's (#6664). A save of these very bytes loses nothing either way.
        held = _regular_or_none(named)
        return held is None or hashlib.sha256(held).hexdigest() != wrote
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        from apm_cli.core.remediation import kept_note
        from apm_cli.utils.console import _rich_warning

        reason = f"it cannot be read ({exc.strerror or exc}), so APM cannot prove it wrote it"
        _rich_warning(kept_note(str(named), reason, "Check it before you retry."), symbol="warning")
        return True


# The apm.yml paths this process journals; each published one's write token -> the
# sha256 of the bytes that write produced (#6649, #6664).
_JOURNALED: set[Path] = set()
_WRITTEN: dict[tuple[int, ...], str] = {}


def _write_token(status: os.stat_result) -> tuple[int, ...]:
    return (status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns, status.st_size)


def forget_invocation_state() -> None:
    """End one attempt: no kept edit, digest, overlay or journal reaches the next (#6467).

    Run when a command ends and when a journal starts with no transaction of this
    process live, so a later command in the same process restores its own apm.yml.
    """
    global _ACTIVE
    _KEPT_FOR_USER.clear()
    _JOURNALED.clear()
    _WRITTEN.clear()
    if _ACTIVE is not None:
        _ACTIVE._forget_staged()  # its lockfile companion too
        _ACTIVE = None
    if _STAGED:
        _STAGED.clear()
        _forget_manifest_reads()


def publish_now(journal: ManifestJournal) -> Callable[[], None]:
    """Nothing staged for the lockfile: publish the staged apm.yml now, then drop the record."""

    def publish() -> None:
        publish_staged_manifest(journal)
        journal.discard()

    return publish


def drop_staged_manifest(journal: ManifestJournal | None, logger: Any) -> bool:
    """Roll back an apm.yml this attempt only staged (#6383): it never reached disk.

    ``False`` when nothing was staged; the outcome names what is on disk (#6664)."""
    if journal is None or journal.staged is None:
        return False
    if journal._publishing:  # interrupted mid-publish: the caller restores apm.yml
        journal._forget_staged()
        return False
    from apm_cli.install.manifest_restore import report_dropped

    report_dropped(journal, logger)  # discards the record, then names the outcome
    return True


def _write_manifest(
    path: Path, text: str, exact: bool, before_publish: Callable[[], bool] | None = None
) -> None:
    """Replace the manifest (a link's referent) with *text* in one rename."""
    from apm_cli.utils.atomic_io import atomic_write_text, normalize_crlf_to_lf, umask_file_mode

    target = _resolved(path)  # renaming onto a link would replace the link
    data = (text if exact else normalize_crlf_to_lf(text)).encode("utf-8")  # as atomic_io writes
    atomic_write_text(
        target,
        text,
        new_file_mode=umask_file_mode(target),
        normalize_line_endings=not exact,
        before_publish=before_publish,
        written=lambda status: _WRITTEN.__setitem__(
            _write_token(status), hashlib.sha256(data).hexdigest()
        ),
    )


def _forget_manifest_reads() -> None:
    """Drop parsed apm.yml memos, so this command reads the staged bytes (or the file) next."""
    import sys

    package = sys.modules.get("apm_cli.models.apm_package")
    if package is not None:
        package.clear_apm_yml_cache()


def _regular_or_none(path: Path) -> bytes | None:
    """apm.yml's bytes through any link, never blocking; ``None`` if missing or not a file."""
    try:
        return read_regular_or_none(path, follow_links=True)
    except NotRegularFileError:
        return None


def _link_text(path: Path) -> str | None:
    return os.readlink(path) if path.is_symlink() else None


def _resolved(path: Path) -> Path:
    return Path(os.path.realpath(path)) if path.is_symlink() else path


def manifest_link_identity(path: Path) -> tuple[str | None, str | None]:
    """``(link text, referent)`` of *path*, or ``(None, None)`` for a plain file.

    Taken with the snapshot, so a rollback can tell the link was re-pointed.
    """
    link = _link_text(path)
    return link, (str(_resolved(path)) if link is not None else None)


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _load(path: Path, workspace: Path) -> dict[str, Any]:
    from apm_cli.utils.path_security import read_regular_file

    record = json.loads(read_regular_file(path).decode("utf-8"))  # never a link or a FIFO
    if not isinstance(record, dict) or (record.get("format"), record.get("version")) != (
        _FORMAT,
        _VERSION,
    ):
        from apm_cli.install.unfinished_marker import UnsupportedRecord

        stamped = isinstance(record, dict) and ("format" in record or "version" in record)
        raise (UnsupportedRecord if stamped else ValueError)("unknown format or version")
    if record.get("workspace") != str(workspace):
        raise ValueError("the record names another workspace")
    manifest = record.get("manifest")
    if not isinstance(manifest, str) or Path(manifest).name not in _NAMES:
        raise ValueError("the record names a file other than an apm.yml")
    if not all(_strings(record.get(k)) for k in _LISTS):
        raise ValueError("the record is malformed")
    if not all(isinstance(record.get(k), str | None) for k in ("link", "resolved")):
        raise ValueError("the record is malformed")
    record.setdefault("command", "install")  # records written before #5676
    if record["command"] not in _COMMANDS:
        raise ValueError("the record is malformed")
    prior = record.get("prior")
    record["prior"] = base64.b64decode(prior, validate=True) if prior is not None else None
    return record


_COMMANDS = ("install", "update")


_LISTS = ("written", "packages", "options", "bootstrap_options")


def _retry(record: dict[str, Any]) -> str:
    """The arguments of the exact ``apm install`` that repeats the interrupted add."""
    bootstrap = record["bootstrap_options"] if record["prior"] is None else []
    return shell_words([*record["options"], *bootstrap, *record["packages"]])


def _interrupted(record: dict[str, Any]) -> str:
    """The exact command the record interrupted: ``apm install <args>`` or ``apm update``."""
    return " ".join(word for word in ("apm", record["command"], _retry(record)) if word)


def _same_link(record: dict[str, Any], target: Path, path: Path, logger: Any) -> Path:
    """The file replay restores: *target*, or the referent of the same link it found.

    A link that changed since the interrupted install is never replaced or
    followed: replay refuses and names the fix.
    """
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.utils.diagnostics import printable_ascii_text

    link, resolved = record.get("link"), record.get("resolved")
    if _link_text(target) == link and (link is None or str(_resolved(target)) == resolved):
        return _resolved(target)
    if logger is not None:
        logger.error(
            f"{target} is not the link an interrupted install found "
            f"(it pointed to {printable_ascii_text(link) if link else 'no other file'}), "
            "so it was not restored. "
            f"Check that {target.name} declares what you want, delete {path}, "
            "then run the command again."
        )
    raise InstallFailureAlreadyRendered(f"manifest link changed since {path}")


def _settle_other_source(record: dict[str, Any], target: Path, path: Path, logger: Any) -> None:
    """Refuse while another source's live record can still be replayed there; else drop it."""
    from apm_cli.core.remediation import INTERRUPTED_ADD_ORPHANED, INTERRUPTED_ADD_PENDING
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.utils.diagnostics import printable_ascii_text

    source = printable_ascii_text(str(target.parent))
    if not target.parent.is_dir():
        # Its source is gone: no command can replay the record there.
        _remove(path)
        if logger is not None:
            logger.warning(
                f"The interrupted 'apm install {_retry(record)}' from {source} can no longer "
                f"be restored: {source} is gone, so its record {path} was dropped. "
                f"{INTERRUPTED_ADD_ORPHANED.sentence()}"
            )
        return
    pending = INTERRUPTED_ADD_PENDING.bind(source=source)
    if scope := _scope_prefix(record["options"]):
        pending = pending.with_command(f"apm install {shell_words(scope)}")
    if logger is not None:
        logger.error(
            f"An interrupted 'apm install {_retry(record)}' from {source} is still pending "
            f"for this workspace. {pending.sentence()}"
        )
    raise InstallFailureAlreadyRendered(f"pending manifest record {path}")


def replay_abandoned_manifest(workspace: Path, logger: Any, manifest: Path) -> None:
    """Restore the ``apm.yml`` an install killed before its lock commit left (#5454).

    Call under the lifecycle lock, before the command reads *manifest*, the
    command's source ``apm.yml`` and the only file it may restore; a record
    naming any other file is left alone.
    Raises ``InstallFailureAlreadyRendered`` when the record cannot be read.
    """
    from apm_cli.core.remediation import (
        INTERRUPTED_ADD_KEPT,
        INTERRUPTED_ADD_RETRY,
        INTERRUPTED_UPDATE_RETRY,
    )
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    workspace = Path(os.path.abspath(workspace))
    path = _record_path(workspace)
    _abandon_in_process(path)  # an earlier attempt of this process, refused or not (#6467)
    from apm_cli.install.unfinished_marker import replay_listed

    folder = Path(os.path.abspath(manifest)).parent
    replay_listed(folder, logger)  # records keyed elsewhere
    from apm_cli.core.scope import manifest_referent_workspace

    if (referent := manifest_referent_workspace(folder)) is not None:
        # The folder a linked apm.yml names: the reader checks it, so install replays it.
        replay_listed(referent, logger)
    if not present(path):
        return
    try:
        record = _load(path, workspace)
    except (json.JSONDecodeError, UnicodeDecodeError):  # a torn write, never a trust failure
        from apm_cli.install.unfinished_marker import set_aside

        set_aside(path, logger)
        return
    except (OSError, ValueError, RecursionError) as exc:  # nested too deeply: refused too
        from apm_cli.install.unfinished_marker import refused_record

        if logger is not None:
            logger.error(refused_record(path, exc))
        raise InstallFailureAlreadyRendered(f"unreadable manifest record {path}") from None
    if record.get("kept"):  # a rollback kept the user's save there (#6649): never touched
        _retire(path, record)
        if logger is not None:
            logger.warning(
                f"An interrupted install's record is retired: {record['manifest']} keeps "
                "the save you made while it was rolled back."
            )
        return
    target = Path(record["manifest"])
    lock = _lock_identity(workspace)
    if (record.get("commit") is not None and lock == record["commit"]) or lock != record.get(
        "lock"
    ):
        # The killed install's lockfile reached disk, or a later command changed
        # it: nothing is left to restore, whichever source the record names.
        _retire(path, record)
        return
    if target != Path(os.path.abspath(manifest)):
        # Never trust the record's own path, and never let another source's
        # install overwrite a live record: refuse until that source replays it.
        _settle_other_source(record, target, path, logger)
        return
    from apm_cli.utils.atomic_io import entries_identity

    restore_to = _same_link(record, target, path, logger)
    prior = record["prior"]
    judged = entries_identity(restore_to, _resolved(restore_to))  # what the check below proves
    current = _regular_or_none(target)
    retry = _retry(record)
    fix = _interrupted(record)
    update = record["command"] == "update"
    change = "changed in" if update else "added to"
    retry_advice = (
        INTERRUPTED_UPDATE_RETRY.with_command(fix).sentence()
        if update
        else INTERRUPTED_ADD_RETRY.bind(packages=retry).sentence()
    )
    if current == prior:
        # The add staged apm.yml until its commit point (#6383): nothing to put back.
        _retire(path, record)
        if logger is not None:
            logger.warning(
                f"An interrupted '{fix}' never locked what it {change} {target.name}, "
                f"which kept its bytes from before that {record['command']}. {retry_advice}"
            )
        return
    if current is None or _digest(current) not in record["written"]:
        _retire(path, record)
        kept = INTERRUPTED_ADD_KEPT
        if scope := _scope_prefix(record["options"]):
            kept = kept.with_command(f"apm install {shell_words(scope)}")
        if logger is not None:
            logger.warning(
                f"An interrupted '{fix}' never locked what it {change} {target.name}, which "
                f"changed since, so it was kept as is. {kept.sentence()}"
            )
        return
    from apm_cli.install.manifest_restore import ManifestKept, mark_kept, remove_created_manifest

    try:
        if prior is None:  # the file the install created, never a link to it
            remove_created_manifest(restore_to, judged)
        else:
            restore_manifest_from_snapshot(restore_to, prior, judged)  # a link stays a link
    except ManifestKept as exc:  # the record stays, marked: the next run retires it (#6649)
        mark_kept(path, workspace, manifest)
        if logger is not None:
            logger.error(
                f"{exc}; the interrupted install's record is kept at {path}. {retry_advice}"
            )
        raise InstallFailureAlreadyRendered(str(exc)) from None
    _retire(path, record)
    if logger is not None:
        logger.warning(
            f"An interrupted '{fix}' never locked what it {change} {target.name}; "
            f"{target.name} was restored to its state before that {record['command']}. "
            + retry_advice
        )


def unfinished_manifest_advice(
    workspace: Path, *, stops: bool = True, user_scope: bool = False, cwd: Path | None = None
) -> str | None:
    """Why a command that reads project state must stop: a record a kill left (#6383).

    An ``apm install <package>`` (or migrating ``apm update``) killed before it
    dropped its record leaves the project somewhere between before and after it.
    Only an install entry replays the record and decides whether it settles or
    restores; any other command stops on it, whatever its marks, changes nothing,
    and names the record's own retry, the one command that converges (#6649 G2).
    ``None`` when no record is left.
    ``stops=False`` words it for a command that reports what it finds (``apm audit``).
    """
    workspace = Path(os.path.abspath(workspace))
    path = _record_path(workspace)
    if not present(path):
        return None
    try:
        record = _load(path, workspace)
    except (json.JSONDecodeError, UnicodeDecodeError):  # a torn write: install sets it aside
        from apm_cli.install.unfinished_install import torn_advice

        return torn_advice(path, user_scope)
    except (OSError, ValueError, RecursionError) as exc:  # replay refuses it: the same words
        from apm_cli.install.unfinished_marker import refused_record

        return refused_record(path, exc)
    from apm_cli.core.remediation import INTERRUPTED_ADD_RETRY, INTERRUPTED_UPDATE_RETRY

    fix = _interrupted(record)
    retry = (
        INTERRUPTED_UPDATE_RETRY.with_command(fix)
        if record["command"] == "update"
        else INTERRUPTED_ADD_RETRY.bind(packages=_retry(record))
    )
    source = os.path.realpath(os.path.dirname(record["manifest"]))  # never through apm.yml
    here = os.path.realpath(os.getcwd() if cwd is None else cwd)  # where the reader started
    if "--global" not in record["options"] and here != source:
        # The retry reads apm.yml where it runs: a reader below or beside the project
        # names the folder the interrupted command ran in (#6649).
        from dataclasses import replace

        from apm_cli.utils.diagnostics import printable_ascii_text

        retry = replace(retry, before=f"change to {printable_ascii_text(source)}")
    stopped = ", so this command stopped without reading it" if stops else ""
    return f"An interrupted install ('{fix}') left its record{stopped}; nothing was lost. {retry.sentence()}"


def restore_manifest_from_snapshot(
    manifest_path: Path, snapshot: bytes, judged: tuple | None = None
) -> None:
    """:func:`apm_cli.install.manifest_restore.restore_manifest_from_snapshot` (#6649)."""
    from apm_cli.install.manifest_restore import restore_manifest_from_snapshot as restore

    restore(manifest_path, snapshot, judged)


def rollback_manifest(
    manifest_path: Path,
    snapshot: bytes | None,
    logger: Any,
    manifest_existed: bool | None = None,
    link: tuple[str | None, str | None] | None = None,
    journal: ManifestJournal | None = None,
) -> None:
    """Best-effort restore or removal of the attempt's manifest.

    *link* is :func:`manifest_link_identity` at snapshot time. A link re-pointed
    since then is never followed: its new referent stays byte-identical and
    the snapshot is kept as recovery data (#5707), as replay does with
    :func:`_same_link`. An apm.yml *journal* only staged is dropped instead (#6383).
    """
    if drop_staged_manifest(journal, logger):
        return
    if manifest_existed is None:
        manifest_existed = snapshot is not None or present(manifest_path, follow_links=True)
    if not manifest_existed:
        from apm_cli.install.manifest_restore import (
            ManifestKept,
            mark_kept,
            note_kept,
            remove_created_manifest,
        )
        from apm_cli.utils.atomic_io import entries_identity

        if not present(manifest_path, follow_links=True):
            return
        judged = entries_identity(manifest_path, _resolved(manifest_path))  # before the read
        if restore_overwrites_user(manifest_path):
            if journal is not None:  # the user's file now: replay never removes it (#6649)
                mark_kept(journal.path, journal.workspace, manifest_path)
            return  # the user edited the file this install created (#6649)
        try:
            remove_created_manifest(manifest_path, judged)
            if logger is not None:
                logger.progress("Removed apm.yml created by the failed install.")
        except ManifestKept as exc:
            note_kept(journal, manifest_path, logger, exc)
        except Exception as exc:
            if logger is not None:
                logger.warning(
                    f"Failed to remove {manifest_path} created by this install: {exc}. "
                    "Inspect and remove that new manifest before retrying."
                )
        return
    from apm_cli.install import manifest_restore as _mr
    from apm_cli.install.manifest_restore import ManifestKept, keep_unrestored_snapshot, note_kept
    from apm_cli.utils.atomic_io import entries_identity

    try:  # the entries the ownership check below proves: a save after it is kept (#6649)
        judged = entries_identity(manifest_path, _resolved(manifest_path))
        if snapshot is None or restore_overwrites_user(manifest_path):
            return None if snapshot is None else _mr.keep_user_save(manifest_path, logger)
        if link is not None and manifest_link_identity(manifest_path) != link:
            keep_unrestored_snapshot(manifest_path, snapshot, logger)
            return
        if _regular_or_none(manifest_path) == snapshot:
            return
        if journal is None and _mr.kept_unjournaled_save(manifest_path, snapshot, logger):
            return  # this command never wrote apm.yml: the bytes there are the user's
        restore_manifest_from_snapshot(manifest_path, snapshot, judged)  # a link stays a link
        if logger is not None:
            logger.progress("apm.yml restored to its previous state.")
    except ManifestKept as exc:  # a save since the check: replay never restores over it
        note_kept(journal, manifest_path, logger, exc)
    except Exception as exc:
        if logger is not None:
            logger.warning(
                f"Failed to restore apm.yml: {exc}. Inspect the recovery data before retrying."
            )


# Transactions holding the lifecycle lock in this process, innermost last; held
# weakly, so an abandoned transaction is still collected and releases its lock.
_OWNERS: list[weakref.ref] = []


def register_manifest_owner(owner: Any, *, live: bool = True) -> None:
    """Register (or drop) *owner*, an install transaction that may journal apm.yml."""
    _OWNERS[:] = [ref for ref in _OWNERS if ref() is not None and ref() is not owner]
    if live:
        _OWNERS.append(weakref.ref(owner))


def journal_manifest_write(manifest_path: Path, text: str) -> bool:
    """Publish *text* to *manifest_path* through the live transaction that owns it.

    ``False`` when no transaction holding the lifecycle lock owns that apm.yml:
    the caller writes it itself, as before (#5676).
    """
    path = Path(os.path.abspath(manifest_path))
    for ref in reversed(_OWNERS):
        owner = ref()
        if owner is not None and Path(os.path.abspath(owner.manifest_path)) == path:
            return owner.journal_manifest_write(text)
    return False
