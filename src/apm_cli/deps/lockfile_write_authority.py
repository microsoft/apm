"""Single owner of when ``apm.lock.yaml`` reaches disk (#4086).

``LockFile.write`` decides *what* a lockfile holds (generator stamp, legacy
timestamp, no-op detection); this module decides *when* those bytes are
persisted, and by whom.

The writers form a closed set: each :class:`LockfileWriter` names one command
entry point, which declares itself with :func:`lockfile_writer`.  A command
refuses a lockfile it may not rewrite before it records anything, so its write
scope opens only at its first lockfile write.  Inside the scope every
``LockFile.write`` is staged in memory, every ``LockFile.read`` (and
:func:`lockfile_exists`) sees the staged document, and the command commits
the final document once, when it completes.  A command therefore writes the
lockfile at most once, however many phases record state in it.  Nested
writers (``apm update`` running the install service) join the outer one.

A command commits what it staged when it completes, and also when it fails
after changing state: an install that deployed files and then exits non-zero
(a later MCP conflict, a native write failure) keeps the lockfile records of
what reached disk.  Most refusals happen before the first write, so nothing
is staged to commit.  A check refusal raised after staging (an exception
class with ``refuses_commit = True``, such as an org-policy or install-time
audit block, anywhere in the error's cause chain) or an interrupt (Ctrl-C,
or SIGTERM, which the CLI raises as one) discards what was staged; any other
failure, including a non-zero ``sys.exit`` after the first staged write,
commits it.  An install whose transaction rolls its deployed files back
discards what it staged first (:func:`discard_staged_lockfile_writes`), so
the lockfile keeps its pre-command bytes as well (#4282).  Two explicit commit points
flush earlier: :func:`flush_lockfile_writes` runs before state outside APM's
transaction must agree with the lockfile (native plugin registration, user
lifecycle scripts, a command's own durable checkpoint).  State bound to the
committed lockfile waits for the commit through :func:`after_lockfile_commit`.  Removal and rollback
go through :func:`remove_lockfile` and :func:`restore_lockfile_bytes` so a
staged document never resurrects a lockfile a writer deleted or restored.

Staged documents are visible only inside this process; serializing commands
across processes stays with the lifecycle lock (``install/locking.py``).
Outside a writer (library callers, unit tests) ``LockFile.write`` persists
immediately.  ``--frozen`` suppression is decided by ``LockFile.write`` before
it reaches this module, so withheld writes are never staged or flushed.
"""

from __future__ import annotations

import contextlib
import functools
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import ParamSpec, TypeVar

from .lockfile_read_memo import forget_lockfile_read

_P = ParamSpec("_P")
_R = TypeVar("_R")


class LockfileWriter(StrEnum):
    """The closed set of command entry points allowed to persist the lockfile.

    ``apm mcp install`` forwards to ``apm install --mcp`` (``INSTALL_MCP``);
    ``apm deps update`` is an ``UPDATE``; ``apm lock`` runs the install
    service in lockfile-only mode under ``LOCK``; ``apm unpack`` records the
    files it wrote under ``UNPACK``; ``apm init --discover --apply`` pins the
    skills it declares in place under ``INIT`` (#6550); ``apm targets remove`` of
    the last team harness migrates the lockfile to the empty team under ``TARGETS``.
    """

    INSTALL = "install"
    INSTALL_MCP = "install-mcp"
    INSTALL_BUNDLE = "install-bundle"
    LOCK = "lock"
    UPDATE = "update"
    UNINSTALL = "uninstall"
    PRUNE = "prune"
    COMPILE = "compile"
    UNPACK = "unpack"
    INIT = "init"
    TARGETS = "targets"


class _Removed:
    """Marks a lockfile a writer deleted inside the scope."""


_REMOVED = _Removed()


class StagedDocument:
    """A lockfile document staged as data and serialized only when its text is needed.

    A command can stage several documents for one path before it commits; only
    the text a reader or the commit asks for is ever emitted (#4939). *document*
    is a private plain copy the safe dumper round-trips, so ``render`` returns
    the exact text an eager write would have staged.
    """

    __slots__ = ("_render", "_text", "document")

    def __init__(self, document: object, render: Callable[[object], str]) -> None:
        self.document = document
        self._render = render
        self._text: str | None = None

    def text(self) -> str:
        if self._text is None:
            self._text = self._render(self.document)
        return self._text


@dataclass
class _WriteScope:
    """What one writer has staged since its first lockfile write."""

    writer: LockfileWriter
    pending: dict[Path, str | StagedDocument | _Removed] = field(default_factory=dict)
    after_commit: list[Callable[[], None]] = field(default_factory=list)
    # Run just before the staged documents are written (#4863).
    before_commit: list[Callable[[], None]] = field(default_factory=list)
    # Run when the staged documents never reach disk: a failed commit or an
    # abandoned command (#4664).
    if_uncommitted: list[Callable[[], None]] = field(default_factory=list)
    # False while only provisional corrections are staged: a failure then
    # commits nothing, because the command has not changed state yet.
    changed_state: bool = False
    # The exact bytes each committed write replaced (None: no lockfile was there), read
    # once by the commit itself to compare, so a later failure can put them back (#6383).
    replaced: dict[Path, bytes | None] = field(default_factory=dict)
    # Run with each path and the exact bytes about to be written there (#6383).
    before_write: list[Callable[[Path, bytes], None]] = field(default_factory=list)


@dataclass
class _Writer:
    writer: LockfileWriter
    scope: _WriteScope | None = None


_active_writer: ContextVar[_Writer | None] = ContextVar("apm_lockfile_writer", default=None)
_provisional: ContextVar[bool] = ContextVar("apm_lockfile_provisional", default=False)


@dataclass
class LockfileWriterObservation:
    """Read-only record of which writers commands declared and which opened a scope."""

    declared: list[LockfileWriter] = field(default_factory=list)
    opened: list[LockfileWriter] = field(default_factory=list)

    def clear(self) -> None:
        self.declared.clear()
        self.opened.clear()


_observers: list[LockfileWriterObservation] = []


@contextmanager
def observe_lockfile_writers() -> Iterator[LockfileWriterObservation]:
    """Observe the single-writer contract without changing it.

    Each outermost :func:`lockfile_write_scope` appends its writer to
    ``declared``; each write scope it opens (its first staged write) appends
    to ``opened``. Nothing about staging or committing changes.
    """
    observation = LockfileWriterObservation()
    _observers.append(observation)
    try:
        yield observation
    finally:
        _observers.remove(observation)


def _key(path: Path) -> Path:
    # Absolute, not resolved: a symlinked lockfile must stay a symlink so the
    # writer can refuse it, and a cwd change later in the command must not
    # move the destination.
    return Path(os.path.abspath(path))


def _scope(*, open_: bool = False) -> _WriteScope | None:
    active = _active_writer.get()
    if active is None:
        return None
    if active.scope is None and open_:
        active.scope = _WriteScope(active.writer)
        for observation in _observers:
            observation.opened.append(active.writer)
    if open_ and not _provisional.get():
        active.scope.changed_state = True
    return active.scope


def _refused(error: BaseException) -> bool:
    """Whether *error*, or an error in its cause/context chain, is a check refusal.

    A refusal (an exception class with ``refuses_commit = True``, such as an
    org-policy block) means the command must commit nothing (#4085).
    """
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if getattr(type(current), "refuses_commit", False):
            return True
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return False


def _commits(error: BaseException) -> bool:
    """Whether a command ending in *error* still commits what it staged.

    A failure after a state change records that change, whether it is raised
    or reported through ``sys.exit``: the scope opens only at the first staged
    write, so staged state means the command already changed state. A check
    refusal (anywhere in the error's cause or context chain) and an interrupt
    abandon the command.
    """
    if _refused(error):
        return False
    return isinstance(error, Exception | SystemExit | _click_exit())


def commits_on_failure(error: BaseException) -> bool:
    """Whether a command failing with *error* still commits what it staged.

    A phase that must leave disk matching the lockfile the failure commits
    (native Claude registration after a failed MCP reconcile, #4329) asks
    here instead of re-deriving the refusal and interrupt rules.
    """
    return _commits(error)


def _click_exit() -> type[BaseException]:
    from click.exceptions import Exit

    return Exit


@contextmanager
def lockfile_write_scope(writer: LockfileWriter) -> Iterator[None]:
    """Run as *writer*: stage its lockfile writes, commit them once on success."""
    if not isinstance(writer, LockfileWriter):
        raise TypeError(f"{writer!r} is not a registered lockfile writer")
    if _active_writer.get() is not None:
        yield
        return
    from ..core.termination import close_durable_window

    close_durable_window()  # a previous scope's commit does not cover this one (#6457)
    for observation in _observers:
        observation.declared.append(writer)
    active = _Writer(writer)
    token = _active_writer.set(active)
    try:
        yield
    except BaseException as error:
        if active.scope is not None:
            if active.scope.changed_state and _commits(error):
                try:
                    _commit_or_abandon(active.scope)
                except LockfileCommitError as failed:
                    reported = _reported_failure(error)
                    _report_commit_failure(failed, continuation=reported)
                    if not reported:
                        raise
            else:
                _abandon(active.scope)
        raise
    else:
        if active.scope is not None:
            try:
                _commit_or_abandon(active.scope, seam=True)
            except LockfileCommitError as failed:
                _report_commit_failure(failed, continuation=False)
                raise
    finally:
        _active_writer.reset(token)


def _reported_failure(error: BaseException) -> bool:
    """Whether the command already reported its failure and exits non-zero."""
    if isinstance(error, SystemExit):
        return error.code not in (0, None)
    return isinstance(error, _click_exit()) and error.exit_code != 0


def _report_commit_failure(error: LockfileCommitError, *, continuation: bool) -> None:
    """Name a failed lockfile commit once, ending with its catalog remedy.

    After a command that already reported its own failure (the scope-exit retry,
    #6383), one continuation line follows that report and the command keeps its
    exit code. Otherwise the commit error itself is the failure: an ``[x]`` line,
    then the remedy, and the CLI's last-resort handler prints nothing more.
    """
    from ..core.remediation import LOCKFILE_COMMIT_FAILED
    from ..utils.console import _rich_echo, _rich_error
    from ..utils.diagnostics import printable_ascii_text

    remedy = LOCKFILE_COMMIT_FAILED.sentence()
    message = printable_ascii_text(str(error))
    if continuation:
        _rich_echo(f"{message}. {remedy}", err=True)
    else:
        _rich_error(message, symbol="error")
        _rich_echo(remedy, err=True)
    error.reported = True


_seam_held = False


def commit_point_seam_for_tests() -> None:
    """Installed-binary fault seam at a command's commit point.

    ``APM_TEST_LOCK_COMMIT=hold:<marker>`` writes *marker* and waits (once per
    process) so a test can signal the command after it changed state and
    staged its lockfile, before it commits; ``APM_TEST_LOCK_COMMIT=kill`` ends
    the process there, as a killed process would, with nothing committed.
    Install reaches it before the transaction releases its deploy journal.
    """
    global _seam_held
    seam = os.environ.get("APM_TEST_LOCK_COMMIT", "")
    if seam == "kill":
        os._exit(137)
    if seam.startswith("hold:") and not _seam_held:
        import time

        _seam_held = True
        Path(seam[len("hold:") :]).write_text("staged\n", encoding="ascii")
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            time.sleep(0.05)


def lockfile_writer(writer: LockfileWriter) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Declare a command entry point as the lockfile writer *writer*."""

    def decorate(function: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(function)
        def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with lockfile_write_scope(writer):
                return function(*args, **kwargs)

        return wrapped

    return decorate


def stage_lockfile(path: Path, serialized: str | StagedDocument) -> bool:
    """Stage *serialized* for *path* inside a writer; ``False`` outside one.

    ``LockFile.write`` already raised any refusal (symlinked or
    newer-generator lockfile) at the call site.
    """
    scope = _scope(open_=True)
    if scope is None:
        return False
    key = _key(path)
    # Re-insert so commit order follows the latest write.
    scope.pending.pop(key, None)
    scope.pending[key] = serialized
    return True


def _disk_text(path: Path) -> str | None:
    from .lockfile_regular import read_lockfile_text

    try:
        return read_lockfile_text(path)
    except FileNotFoundError:
        return None


def _disk_bytes(path: Path) -> bytes | None:
    from .lockfile_regular import read_lockfile_bytes

    try:
        return read_lockfile_bytes(path)
    except FileNotFoundError:
        return None


def staged_lockfile_text(path: Path) -> str | None:
    """Return the document this command staged for *path*, else its on-disk text.

    ``None`` means no lockfile: never written, or removed by this command.
    """
    scope = _scope()
    if scope is not None:
        staged = scope.pending.get(_key(path))
        if isinstance(staged, _Removed):
            return None
        if isinstance(staged, StagedDocument):
            return staged.text()
        if staged is not None:
            return staged
    return _disk_text(path)


def staged_lockfile_document(path: Path) -> StagedDocument | None:
    """The document this command staged for *path* as data, if it was staged that way."""
    scope = _scope()
    if scope is None:
        return None
    staged = scope.pending.get(_key(path))
    return staged if isinstance(staged, StagedDocument) else None


def staged_document_copy(path: Path) -> dict | None:
    """A private copy of the document staged as data for *path*: its text's parse."""
    from ..utils.yaml_io import copy_plain_tree

    staged = staged_lockfile_document(path)
    if staged is None or not isinstance(staged.document, dict):
        return None
    return copy_plain_tree(staged.document)


def stage_document(path: Path, document: dict) -> bool:
    """Stage plain *document* for *path*, emitted only when its text is needed (#4939).

    ``False`` outside a writer: the caller then writes the text now.
    """
    from .lockfile_container import render_staged_document

    return stage_lockfile(path, StagedDocument(document, render_staged_document))


def staged_entry(path: Path) -> object | None:
    """The entry this command staged (or removed) for *path*, by identity; else ``None``."""
    scope = _scope()
    return None if scope is None else scope.pending.get(_key(path))


def has_staged_lockfile(path: Path) -> bool | None:
    """``True``/``False`` when this command staged or removed *path*; else ``None``."""
    scope = _scope()
    if scope is None:
        return None
    staged = scope.pending.get(_key(path))
    if staged is None:
        return None
    return not isinstance(staged, _Removed)


def lockfile_exists(path: Path) -> bool:
    """Whether *path* holds a lockfile, counting what this command staged."""
    staged = has_staged_lockfile(path)
    return path.exists() if staged is None else staged


def remove_lockfile(path: Path) -> None:
    """Delete the lockfile at *path* and anything staged for it."""
    scope = _scope(open_=True)
    if scope is not None:
        key = _key(path)
        scope.pending.pop(key, None)
        scope.pending[key] = _REMOVED
    path.unlink(missing_ok=True)
    forget_lockfile_read(path)


def restore_lockfile_bytes(path: Path, data: bytes) -> None:
    """Roll *path* back to *data*, discarding anything staged for it."""
    from ..utils.atomic_io import atomic_write_text

    scope = _scope()
    if scope is not None:
        scope.pending.pop(_key(path), None)
    atomic_write_text(path, data.decode("utf-8"), normalize_line_endings=False)
    forget_lockfile_read(path)
    _note_published(path, data)


def replaced_lockfile(path: Path) -> tuple[bool, bytes | None]:
    """``(written, prior)``: whether this command's commit wrote *path*, and the bytes it replaced.

    *prior* is ``None`` when no lockfile was there.
    """
    scope = _scope()
    key = _key(path)
    if scope is None or key not in scope.replaced:
        return False, None
    return True, scope.replaced[key]


def put_back_replaced_lockfile(path: Path) -> bool:
    """Put back the lockfile this command's commit replaced at *path*, byte for byte (#6383).

    The bytes are the ones the commit read to compare before it wrote; nothing
    is read again. ``False`` when this command's commit did not write *path*.
    """
    scope = _scope()
    key = _key(path)
    if scope is None or key not in scope.replaced:
        return False
    prior = scope.replaced.pop(key)
    if prior is not None:
        restore_lockfile_bytes(path, prior)
    else:
        path.unlink(missing_ok=True)
        forget_lockfile_read(path)
    return True


@contextmanager
def provisional_lockfile_writes() -> Iterator[None]:
    """Stage a lockfile correction that commits only with the command's own result.

    A correction staged here (for example restored marketplace provenance)
    reaches disk when the command completes, or with the state change of a
    command that later fails; a command that fails before changing state
    leaves the lockfile byte-identical.
    """
    token = _provisional.set(True)
    try:
        yield
    finally:
        _provisional.reset(token)


@contextmanager
def lockfile_scratch_writes() -> Iterator[None]:
    """Write a private scratch snapshot now, outside the command's lockfile.

    A replay renders a copy of the lockfile into a scratch tree it reads back
    at once; that copy is never the project's lockfile, so it is neither
    staged nor withheld by ``--frozen``.
    """
    from .lockfile import _suppressed_writes

    writer = _active_writer.set(None)
    suppressed = _suppressed_writes.set(None)
    try:
        yield
    finally:
        _suppressed_writes.reset(suppressed)
        _active_writer.reset(writer)


def after_lockfile_commit(action: Callable[[], None], *, first: bool = False) -> None:
    """Run *action* once what this command staged is on disk.

    State bound to the committed lockfile (deployment receipt claims) waits
    for the commit; a discarded or failed commit never runs it. With nothing
    staged, the lockfile on disk is already the committed one. *first* runs
    it before every other action, so a later failing action cannot skip it.
    """
    scope = _scope()
    if scope is None or not scope.pending:
        action()
        return
    if first:
        scope.after_commit.insert(0, action)
    else:
        scope.after_commit.append(action)


# Writes that reach disk with every lockfile commit, right before it (#6383): an
# ``apm.yml`` an install staged in process. Registered when staged, so the order
# holds even when the lockfile commits before the install transaction completes.
_companions: list[Callable[[], None]] = []


def publish_with_lockfile(action: Callable[[], None]) -> None:
    """Run *action* right before the next lockfile write this process commits."""
    if action not in _companions:
        _companions.append(action)


def forget_lockfile_companion(action: Callable[[], None]) -> None:
    """Drop *action* registered by :func:`publish_with_lockfile`, if it never ran."""
    with contextlib.suppress(ValueError):
        _companions.remove(action)


def before_lockfile_commit(action: Callable[[], None]) -> None:
    """Run *action* just before what this command staged is written (#4863).

    With nothing staged, nothing is about to be written.
    """
    scope = _scope()
    if scope is not None and scope.pending:
        scope.before_commit.append(action)


def before_lockfile_write(action: Callable[[Path, bytes], None]) -> None:
    """Run *action* with each path and the exact bytes about to be written there (#6383).

    The deploy journal makes durable there which lockfile it is about to
    commit, so replay can tell a kill after the write from one before it.
    With nothing staged, nothing is about to be written.
    """
    scope = _scope()
    if scope is not None and scope.pending:
        scope.before_write.append(action)


def unless_lockfile_commits(action: Callable[[], None]) -> bool:
    """Run *action* if what this command staged never reaches disk (#4664).

    A failed lockfile write or an abandoned command (a check refusal, an
    interrupt) runs it; a successful commit drops it. Returns ``False`` when
    nothing is staged: the lockfile on disk is already the committed one.
    """
    scope = _scope()
    if scope is None or not scope.pending:
        return False
    scope.if_uncommitted.append(action)
    return True


def _abandon(scope: _WriteScope) -> None:
    """Run the actions bound to a staged lockfile that will never reach disk."""
    actions, scope.if_uncommitted = scope.if_uncommitted, []
    for action in actions:
        action()


def _commit_or_abandon(scope: _WriteScope, *, seam: bool = False) -> None:
    """Commit *scope*; an error or interrupt at the commit point abandons it."""
    try:
        if seam:
            commit_point_seam_for_tests()
        _commit(scope)
    except BaseException:
        _abandon(scope)
        raise


def discard_staged_lockfile_writes() -> None:
    """Drop everything this command staged, so its writer scope commits nothing.

    The install transaction calls this when it rolls its deployed files back
    to their pre-command bytes (#4282): the lockfile then keeps its
    pre-command bytes too, and state bound to the staged document never binds.
    """
    scope = _scope()
    if scope is None:
        return
    scope.pending.clear()
    scope.after_commit.clear()
    scope.before_commit.clear()
    scope.before_write.clear()
    scope.if_uncommitted.clear()
    scope.changed_state = False


class LockfileCommitError(OSError):
    """The commit point could not write a staged lockfile; names the file.

    ``reported`` is set once the writer scope has printed it with its remedy.
    """

    reported = False


def flush_lockfile_writes() -> None:
    """Commit what this command staged now; it keeps staging afterwards."""
    scope = _scope()
    if scope is not None:
        _commit(scope)


def _unpublish(
    published: list[tuple[Path, bytes | None]],
    replaced: dict[Path, bytes | None],
    error: BaseException,
) -> None:
    """A commit stopped: put every written key back, so none of them commits.

    Each restoration is attempted; one that fails is noted on *error*, which stays the
    error the command reports. The one owner of undoing a publish: it also forgets each
    key as replaced. The abort's put-back never rewrites a restored lockfile; a scope-exit
    retry is one fresh all-or-none attempt that ends with either the whole new batch
    published or every lockfile restored (#6383).
    """
    for key, before in reversed(published):
        replaced.pop(key, None)
        try:
            if before is None:
                key.unlink(missing_ok=True)
                forget_lockfile_read(key)
            else:
                restore_lockfile_bytes(key, before)
        except OSError as exc:
            from ..utils.console import _rich_warning

            failure = f"Could not restore {key.name}: {exc.strerror or type(exc).__name__}"
            error.add_note(failure)
            _rich_warning(failure, symbol="warning", err=True)


def _commit(scope: _WriteScope) -> None:
    from ..core.termination import note_durable_commit, raise_if_terminated, termination_held
    from ..utils.atomic_io import atomic_write_text, normalize_crlf_to_lf, umask_file_mode
    from .lockfile import ensure_lockfile_writable
    from .lockfile_document import holds_document, same_document
    from .lockfile_regular import decode_lockfile_bytes

    # Before the journals are marked: a dropped SIGTERM interrupt stops here (#6457).
    raise_if_terminated()
    marks, scope.before_commit = scope.before_commit, []
    notes, scope.before_write = scope.before_write, []
    if scope.pending:
        for mark in marks:
            mark()
    rendered = []
    for key, document in scope.pending.items():
        prior, on_disk = None, False  # a removal is what the command left: noted below
        if not isinstance(document, _Removed):
            prior = _disk_bytes(key)  # one read: compared as text, put back as bytes
            text = None if prior is None else decode_lockfile_bytes(prior)
            if isinstance(document, StagedDocument):
                on_disk = holds_document(text, document.document)
                document = document.text()
            else:
                on_disk = same_document(text, document)
            document = normalize_crlf_to_lf(document)
        rendered.append((key, document, on_disk, prior))
    # The marks and rendering ran; nothing is published yet: a SIGTERM dropped there stops here.
    raise_if_terminated()
    if rendered:  # the staged apm.yml goes to disk with its lockfile, never without it
        companions, _companions[:] = list(_companions), []
        for companion in companions:
            companion()
    published: list[tuple[Path, bytes | None]] = []
    batch = dict(scope.pending)  # what a retry must publish again if this commit stops
    try:
        for key, document, on_disk, prior in rendered:
            if not isinstance(document, _Removed) and not on_disk:
                ensure_lockfile_writable(key)
                for note in notes:  # the exact bytes, named durably just before they are written
                    note(key, document.encode("utf-8"))
                with termination_held():  # replaced and recorded as one step; raised below
                    try:
                        atomic_write_text(
                            key,
                            document,
                            new_file_mode=umask_file_mode(key),
                            normalize_line_endings=False,
                        )
                    except OSError as exc:
                        raise LockfileCommitError(f"Could not generate {key.name}: {exc}") from exc
                    published.append((key, prior))  # the registered read above, put back as bytes
                    scope.replaced[key] = prior
            del scope.pending[key]
            forget_lockfile_read(key)
        # The handoff to durable is one step: a SIGTERM inside it only records itself.
        with termination_held():
            # Published, not yet durable: a SIGTERM dropped while publishing puts it all back.
            raise_if_terminated()
            # On disk: a later failing action must not undo the deploys it records, and a
            # later SIGTERM lets the command finish instead of rolling it back (#6457).
            scope.if_uncommitted.clear()
            note_durable_commit()
    except BaseException as error:
        # A SIGTERM must not stop the put-back half way while abandonment still runs.
        with termination_held():
            _unpublish(published, scope.replaced, error)
            scope.pending.clear()
            scope.pending.update(batch)
        raise
    for key, document, on_disk, _ in rendered:
        if not on_disk:
            _note_published(key, None if isinstance(document, _Removed) else document.encode())
    actions, scope.after_commit = scope.after_commit, []
    for action in actions:
        action()


def _note_published(path: Path, data: bytes | None) -> None:
    """Tell the previous-generation owner what this command left at *path* (#6330)."""
    from .previous_user_state import note_published

    note_published(_key(path), data)


def persist_retired_lockfile(lockfile: object, path: Path) -> None:
    """Commit a lockfile a retirement changed; raises when the write fails.

    The one commit site uninstall and the empty-team migration share
    (req-mf-030 (d)): uninstall catches the failure and warns, while the
    migration lets it abort so its journal puts every file back.
    """
    lockfile.write(path)
