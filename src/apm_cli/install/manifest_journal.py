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
import stat
import tempfile
import weakref
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_FORMAT = "apm-manifest-journal"
_VERSION = 1
_PREFIX = "manifest-"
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


def _write(path: Path, record: dict[str, Any], *, own: bool = False) -> None:
    """Write *record*; *own* first takes its owner lock, so a reader sees its owner live."""
    from apm_cli.install.journal_modes import private_dir
    from apm_cli.utils.atomic_io import atomic_write_text

    private_dir(path.parent)
    if own:
        from apm_cli.install.locking import hold_record_owner

        hold_record_owner(path)
    atomic_write_text(path, json.dumps(record, sort_keys=True), new_file_mode=0o600)


def _remove(path: Path) -> None:
    """Delete the record and, like a discarded deploy journal, its parent once empty."""
    from apm_cli.utils.realpath_win import release_held

    global _ACTIVE
    if _ACTIVE is not None and _ACTIVE.path == path:
        _ACTIVE = None  # this process journals that record no longer

    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    from apm_cli.install.locking import release_record_owner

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
# The apm.yml paths whose save by the user a restore kept (#6664). It outlives the
# journal's record: ``apm update`` restores its pre-migration manifest after the rollback.
_KEPT: set[Path] = set()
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
        return False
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
            # The command the replay advice repeats: ``install`` or ``update`` (#5676).
            "command": command,
            "options": list(options[0]),
            "bootstrap_options": list(options[1]),
            # A symlinked apm.yml: the link text and the file it names (#5454).
            "link": _link_text(self.manifest_path),
            "resolved": str(_resolved(self.manifest_path)),
        }
        _write(self.path, self._record, own=True)
        _ACTIVE = self
        _KEPT.discard(self.manifest_path)  # a new attempt

    def _add(self, digests: list[str]) -> None:
        from apm_cli.utils.atomic_io import note_manifest_write

        note_manifest_write(self.manifest_path, digests=digests)
        new = [d for d in digests if d not in self._record["written"]]
        if new:
            self._record["written"].extend(new)
            _write(self.path, self._record)

    def expect(self, text: str) -> None:
        """Record the bytes a write is about to publish, as LF or platform newlines."""
        lf = text.replace("\r\n", "\n")
        self._add(
            [_digest(v.encode("utf-8")) for v in dict.fromkeys((lf, lf.replace("\n", os.linesep)))]
        )

    def publish(self, text: str, *, exact: bool = False) -> None:
        """Name *text*, then replace the manifest (a link's referent) with it in one rename.

        *exact* keeps *text*'s line endings byte for byte (a CRLF apm.yml stays CRLF).
        """
        from apm_cli.utils.atomic_io import atomic_write_text, umask_file_mode

        self.expect(text)
        if exact:
            self._add([_digest(text.encode("utf-8"))])
        target = _resolved(self.manifest_path)  # renaming onto a link would replace the link
        atomic_write_text(
            target,
            text,
            new_file_mode=umask_file_mode(target),
            normalize_line_endings=not exact,
        )

    def seal(self) -> None:
        """Record the manifest this attempt wrote, so replay may undo exactly it."""
        try:
            self._add([_digest(self.manifest_path.read_bytes())])
        except OSError:
            return

    def mark_commit(self, lockfile_identity: str) -> None:
        """Name the lockfile about to commit: a kill after its write settles the record."""
        self.seal()
        self._record["commit"] = lockfile_identity
        _write(self.path, self._record)

    def discard(self) -> None:
        _remove(self.path)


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
    if path.is_symlink():
        raise ValueError("the record is a symbolic link")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or (record.get("format"), record.get("version")) != (
        _FORMAT,
        _VERSION,
    ):
        raise ValueError("the record has an unknown format or version")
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
    if not os.path.lexists(path):
        return
    try:
        record = _load(path, workspace)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        if logger is not None:
            logger.error(
                f"An interrupted install left a manifest record APM cannot read ({exc}): {path}. "
                f"Check that apm.yml declares what you want, delete {path}, "
                "then run the command again."
            )
        raise InstallFailureAlreadyRendered(f"unreadable manifest record {path}") from None
    target = Path(record["manifest"])
    lock = _lock_identity(workspace)
    if (record.get("commit") is not None and lock == record["commit"]) or lock != record.get(
        "lock"
    ):
        # The killed install's lockfile reached disk, or a later command changed
        # it: nothing is left to restore, whichever source the record names.
        _remove(path)
        return
    if target != Path(os.path.abspath(manifest)):
        # Never trust the record's own path, and never let another source's
        # install overwrite a live record: refuse until that source replays it.
        _settle_other_source(record, target, path, logger)
        return
    restore_to = _same_link(record, target, path, logger)
    prior = record["prior"]
    current = target.read_bytes() if target.is_file() else None
    retry = _retry(record)
    fix = _interrupted(record)
    update = record["command"] == "update"
    change = "changed in" if update else "added to"
    if current == prior:
        _remove(path)
        return
    if current is None or _digest(current) not in record["written"]:
        _remove(path)
        kept = INTERRUPTED_ADD_KEPT
        if scope := _scope_prefix(record["options"]):
            kept = kept.with_command(f"apm install {shell_words(scope)}")
        if logger is not None:
            logger.warning(
                f"An interrupted '{fix}' never locked what it {change} {target.name}, which "
                f"changed since, so it was kept as is. {kept.sentence()}"
            )
        return
    if prior is None:
        restore_to.unlink()  # the file the install created, never a link to it
    else:
        restore_manifest_from_snapshot(restore_to, prior)  # a link stays a link
    _remove(path)
    if logger is not None:
        logger.warning(
            f"An interrupted '{fix}' never locked what it {change} {target.name}; "
            f"{target.name} was restored to its state before that {record['command']}. "
            + (
                INTERRUPTED_UPDATE_RETRY.with_command(fix).sentence()
                if update
                else INTERRUPTED_ADD_RETRY.bind(packages=retry).sentence()
            )
        )


def unfinished_manifest_advice(workspace: Path, *, stops: bool = True) -> str | None:
    """Why a command that reads project state must stop: a live record a kill left (#6383).

    An ``apm install <package>`` (or migrating ``apm update``) killed after it
    wrote ``apm.yml`` and before its lock committed left ``apm.yml`` declaring
    what nothing deployed or locked. Only an install entry replays the record;
    any other command reading the project stops on it, changes nothing, and
    names the command whose one rerun converges. ``None`` when no record
    replay would act on is left: none, a committed or changed lock, or an
    ``apm.yml`` the killed command did not write. ``stops=False`` words it for a
    command that reports what it finds instead (``apm audit``).
    """
    from apm_cli.core.remediation import (
        INTERRUPTED_ADD_ORPHANED,
        INTERRUPTED_ADD_RETRY,
        INTERRUPTED_UPDATE_RETRY,
    )

    workspace = Path(os.path.abspath(workspace))
    path = _record_path(workspace)
    if not os.path.lexists(path):
        return None
    try:
        record = _load(path, workspace)
    except (OSError, ValueError, UnicodeDecodeError):
        return f"An interrupted install left a record APM cannot read: {path}. " + (
            INTERRUPTED_ADD_ORPHANED.sentence()
        )
    lock, target = _lock_identity(workspace), Path(record["manifest"])
    if (record.get("commit") is not None and lock == record["commit"]) or lock != record.get(
        "lock"
    ):
        return None
    try:
        current = target.read_bytes() if target.is_file() else None
    except OSError:
        current = None
    if current == record["prior"] or current is None or _digest(current) not in record["written"]:
        return None
    fix = _interrupted(record)
    retry = (
        INTERRUPTED_UPDATE_RETRY.with_command(fix)
        if record["command"] == "update"
        else INTERRUPTED_ADD_RETRY.bind(packages=_retry(record))
    )
    stopped = ", so this command stopped without reading it" if stops else ""
    return (
        f"An interrupted '{fix}' left {target.name} declaring what it never locked or "
        f"deployed{stopped}. {retry.sentence()}"
    )


def restore_manifest_from_snapshot(manifest_path: Path, snapshot: bytes) -> None:
    """Atomically replace *manifest_path* (a link's referent) with byte-exact *snapshot*.

    apm.yml is user-authored: a link the user made stays a link and its target
    gets the restored bytes, as :meth:`ManifestJournal.publish` writes it (R105
    as amended); renaming onto the link would replace it.
    """
    from apm_cli.utils.atomic_io import umask_file_mode

    destination = _resolved(manifest_path)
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
            os.unlink(temporary_name)
        raise
    try:
        os.replace(temporary_name, destination)
    except OSError as exc:
        raise OSError(
            f"Could not restore {manifest_path}: {exc}. "
            f"Prior manifest snapshot retained at {temporary_name} for recovery."
        ) from exc


def rollback_manifest(
    manifest_path: Path,
    snapshot: bytes | None,
    logger: Any,
    manifest_existed: bool | None = None,
    link: tuple[str | None, str | None] | None = None,
) -> None:
    """Best-effort restore or removal of the attempt's manifest.

    *link* is :func:`manifest_link_identity` at snapshot time. A link re-pointed
    since then is never followed: its new referent stays byte-identical and
    the snapshot is kept as recovery data (#5707), as replay does with
    :func:`_same_link`.
    """
    if manifest_existed is None:
        manifest_existed = snapshot is not None or manifest_path.exists()
    if not manifest_existed:
        if not manifest_path.exists() or kept_user_save(manifest_path, logger):
            return
        try:
            manifest_path.unlink()
            if logger is not None:
                logger.progress("Removed apm.yml created by the failed install.")
        except Exception as exc:
            if logger is not None:
                logger.warning(
                    f"Failed to remove {manifest_path} created by this install: {exc}. "
                    "Inspect and remove that new manifest before retrying."
                )
        return
    try:
        if snapshot is None:
            return
        if link is not None and manifest_link_identity(manifest_path) != link:
            _keep_unrestored_snapshot(manifest_path, snapshot, logger)
            _KEPT.add(Path(os.path.abspath(manifest_path)))  # named once: no later restore
            return
        if manifest_path.exists() and manifest_path.read_bytes() == snapshot:
            return
        if kept_user_save(manifest_path, logger):
            return
        restore_manifest_from_snapshot(manifest_path, snapshot)  # a link stays a link
        if logger is not None:
            logger.progress("apm.yml restored to its previous state.")
    except Exception as exc:
        if logger is not None:
            logger.warning(
                f"Failed to restore apm.yml: {exc}. Inspect the recovery data before retrying."
            )


def kept_user_save(manifest_path: Path, logger: Any = None) -> bool:
    """Whether *manifest_path* holds a save the user made while this command ran (#6664).

    The manifest commit point's guard for every in-process restore: ``True``
    when the bytes on disk (a link's referent) are none this process wrote
    (:func:`~apm_cli.utils.atomic_io.wrote_manifest`), so a restore would
    overwrite the user's save. The save is kept and named once. ``False`` when
    the bytes are the command's, or nothing is on disk: the restore stands.
    Call it only once the bytes on disk differ from the restore's snapshot.
    """
    from apm_cli.utils.atomic_io import wrote_manifest

    path = Path(os.path.abspath(manifest_path))
    if path in _KEPT:
        return True
    try:
        current = _resolved(path).read_bytes()  # sealed-source-exempt: the user's apm.yml
    except OSError:
        return False
    if wrote_manifest(current):
        return False
    _KEPT.add(path)
    message = (
        f"{path.name} changed while this command ran, so that save was kept and nothing "
        f"was restored over it. Check that {path.name} declares what you want, "
        "then run the command again."
    )
    if logger is not None:
        logger.warning(message)
    else:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(message, symbol="warning")
    return True


def write_manifest(manifest_path: Path, text: str) -> None:
    """Write a bootstrapped apm.yml in platform newlines, as before, naming its bytes (#6664)."""
    from apm_cli.utils.atomic_io import note_manifest_write

    manifest_path.write_text(text, encoding="utf-8")
    note_manifest_write(manifest_path, text.replace("\n", os.linesep).encode("utf-8"))


def user_save_kept(manifest_path: Path) -> bool:
    """Whether a restore this process ran kept the user's save of *manifest_path* (#6664)."""
    return Path(os.path.abspath(manifest_path)) in _KEPT


def _keep_unrestored_snapshot(manifest_path: Path, snapshot: bytes, logger: Any) -> None:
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
