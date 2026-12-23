"""The integrator write seam: every deploy write records its path first (#4282).

Integrators never touch a deploy path directly. They call the writers below,
each of which hands the path to :func:`record_before_write` (or, for a
directory it only creates, :func:`record_before_mkdir`) before changing it.
While an install is in progress,
:class:`~apm_cli.install.transaction.InstallTransaction` listens here and
keeps the prior bytes (or the absence) of each path the first time it is
touched (``install/deploy_snapshot.py``), so a failed or interrupted install
can put every touched path back. Paths the install does not touch cost
nothing. Outside an install, the writers just write.

The ``install-deployment-deploy-write-seam`` architecture guard rejects a raw
file write in ``src/apm_cli/integration/`` that bypasses these writers.
"""

from __future__ import annotations

import contextvars
import os
import shutil
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from apm_cli.utils import atomic_io
from apm_cli.utils.realpath_win import release_held

# A block whose reads and writes of a followed -g link share one verified site (#5578).
link_site_scope = atomic_io.link_site_scope

# (path, contents, expected[, size=]): contents=False records only an absent path
# (mkdir); expected is the content hash the write will leave there, or
# "absent" / "dir", or None when the writer cannot know it (#4863).
Recorder = Callable[..., None]
_ABSENT, _DIR = "absent", "dir"

_recorder: Recorder | None = None
# Notified after each write completes: the journal seals what APM wrote (#4863).
_after: Callable[[Path], None] | None = None
# The listening journal's token, so the config file records can name it (#5051).
_journal: str | None = None
_planning = False
_previewing = False
_preview_violation: str | None = None
_audit_installed = False
_guard = threading.Lock()


class PlannedWriteError(RuntimeError):
    """A deploy write reached the seam while install computed its write plan (#4381)."""


class UnseamedPreviewWriteError(BaseException):
    """A dry run reached a filesystem write outside this seam: a bug, never a write (#5541).

    A ``BaseException`` so no integrator's broad ``except Exception`` can swallow it.
    """


_QUIET: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "hook-leaf-kept-quiet", default=False
)  # a dry run names none


@contextmanager
def leaf_names_quiet() -> Iterator[None]:
    """A read-only command names no kept -g plain-name entry: the real run does."""
    token = _QUIET.set(True)
    try:
        yield
    finally:
        _QUIET.reset(token)


@contextmanager
def previewing() -> Iterator[None]:
    """Run integrators to preview what install would change, writing nothing (#5541).

    Every seam writer returns without touching disk. Any other filesystem
    mutation in the block raises :class:`UnseamedPreviewWriteError` before it
    happens (an audit hook), so a dry run fails loud instead of writing.
    """
    global _previewing, _preview_violation
    _install_preview_audit()
    with _guard:
        _previewing, _preview_violation = True, None
    try:
        yield
    finally:
        with _guard:
            _previewing, violation, _preview_violation = False, _preview_violation, None
    if violation is not None:  # raised and swallowed inside the block: still loud
        raise UnseamedPreviewWriteError(violation)


def is_previewing() -> bool:
    """True inside :func:`previewing`; an owner with its own lock skips taking it."""
    return _previewing


_PREVIEW_MUTATIONS = frozenset(
    {
        "os.remove",
        "os.rename",
        "os.mkdir",
        "os.rmdir",
        "os.chmod",
        "os.chown",
        "os.symlink",
        "os.link",
        "os.truncate",
        "os.utime",
        "shutil.copyfile",
        "shutil.copytree",
        "shutil.move",
        "shutil.rmtree",
        "os.chflags",
        "os.setxattr",
        "os.removexattr",
    }
)
# Metadata changes work through a descriptor opened read-only (fchmod, fchown,
# futimes, fchflags): opening it raised no write event, so the descriptor is the write.
_PREVIEW_FD_MUTATIONS = frozenset({"os.chmod", "os.chown", "os.utime", "os.chflags"})
# A child process's writes raise no audit event here, and a preview never needs one.
_PREVIEW_SPAWNS = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
        "os.exec",
        "os.spawn",
        "os.fork",
        "os.forkpty",
        "os.startfile",
    }
)
_OPEN_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _preview_exempt(path: object) -> bool:
    """Writes Python itself makes while code runs: bytecode caches and the null device."""
    if isinstance(path, int):
        return True  # an already-open descriptor; opening it was checked
    text = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
    return text == os.devnull or "__pycache__" in Path(text).parts


def _preview_audit(event: str, args: tuple) -> None:
    global _preview_violation
    if not _previewing:
        return
    if event in _PREVIEW_SPAWNS:
        shown = os.fsdecode(args[0]) if args and isinstance(args[0], (str, bytes)) else event
        message = f"a process spawn ({shown})"
    else:
        path = next(
            (p for p in _preview_written_paths(event, args) if not _preview_exempt(p)), None
        )
        if path is None:
            return
        message = f"a write to {os.fsdecode(path)}"
    _preview_violation = (
        f"BUG: a dry run reached {message} outside the integrator write seam; nothing was "
        "written. Report this to the APM maintainers."
    )
    raise UnseamedPreviewWriteError(_preview_violation)


def _preview_written_paths(event: str, args: tuple) -> tuple[object, ...]:
    """The paths *event* would write, or ``()`` for a read."""
    if event == "open":
        path, mode, flags = (*args, None, None, None)[:3]
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            mode is None and isinstance(flags, int) and flags & _OPEN_WRITE_FLAGS
        )
        return (path,) if writing else ()
    if event == "sqlite3.connect":
        # Its journal and WAL files open below Python's audit events; only an
        # in-memory database is safe (the event does not say whether a
        # "file:...?mode=ro" string is a URI or a file name to create).
        database = args[0] if args else None
        return () if database == ":memory:" else (database,)
    if event in _PREVIEW_FD_MUTATIONS and args and isinstance(args[0], int):
        return (f"<descriptor {args[0]}>",)
    if event in _PREVIEW_MUTATIONS:
        return tuple(a for a in args[:2] if isinstance(a, (str, bytes, os.PathLike)))
    return ()


def _install_preview_audit() -> None:
    """Install the preview guard once per process; it is inert outside :func:`previewing`."""
    import sys

    global _audit_installed
    with _guard:
        if not _audit_installed:
            sys.addaudithook(_preview_audit)
            _audit_installed = True


@contextmanager
def planning() -> Iterator[None]:
    """Run integrators without touching disk while install plans its writes (#4381).

    Directory creation is skipped; any other write raises
    :class:`PlannedWriteError`, so a plan can never deploy a byte.
    """
    global _planning
    with _guard:
        _planning = True
    try:
        yield
    finally:
        with _guard:
            _planning = False


def listen(
    recorder: Recorder, after: Callable[[Path], None] | None = None, journal: str | None = None
) -> None:
    """Route every deploy write through *recorder*, and each finished one through *after*.

    Only InstallTransaction listens; *journal* is its deploy journal's token.
    """
    global _recorder, _after, _journal
    with _guard:
        _recorder, _after, _journal = recorder, after, journal


def stop_listening(recorder: Recorder) -> None:
    """Stop routing deploy writes to *recorder* if it is still the listener."""
    global _recorder, _after, _journal
    with _guard:
        if _recorder == recorder:
            _recorder, _after, _journal = None, None, None


def active_journal() -> str | None:
    """The token of the deploy journal recording writes now, or ``None``."""
    return _journal


@contextmanager
def private_scratch() -> Iterator[None]:
    """Write a private scratch tree no target deploys to: not journaled, not planned.

    The locked render that proves deployment evidence replays packages into
    such a tree, also while install plans its writes (#4381).
    """
    global _recorder, _after, _planning
    with _guard:
        saved = (_recorder, _after, _planning)
        _recorder, _after, _planning = None, None, False
    try:
        yield
    finally:
        with _guard:
            _recorder, _after, _planning = saved


def _refuse_foreign_link(path: str | os.PathLike[str]) -> None:
    """Every seam write refuses a ``-g`` link another user owns at or above *path* (#5578).

    The one owner for all writers (copies, text, directories), not only atomic
    publishes: a write never lands behind a link the user does not own. Free
    outside ``-g``; under it the HOME-to-path walk runs at write time, right
    before each byte or directory, so a link flipped after planning is still
    refused (no memo: a few lstat calls per write, components under HOME only).
    """
    from apm_cli.utils.path_security import refuse_foreign_user_link

    refuse_foreign_user_link(Path(path))


def record_before_write(
    path: str | os.PathLike[str],
    *,
    follow: bool = False,
    expected: str | None = None,
    size: int | None = None,
    walked_at_publish: bool = False,
    target: Path | None = None,
) -> None:
    """Record *path* before it is created, replaced or removed.

    *follow* marks a writer that writes through a symlink (an append or an
    in-place write): the link's destination is recorded too, since that is
    where the bytes change. Replacing or removing writers record the link only.
    *target* is that destination as a held link site verified it
    (``atomic_io.holding_link_site``): recorded as is, never re-resolved.
    *size* is the byte length of the content *expected* hashes, when the writer knows it (#5411).
    *walked_at_publish* marks a writer whose atomic publish walks the path itself
    (``atomic_io._link_site``): that walk, closest to the write, is the one kept.
    """
    if _planning:
        raise PlannedWriteError(f"Install planned a write to {path} before its preflight passed")
    if not walked_at_publish:
        _refuse_foreign_link(path)
    recorder = _recorder
    if recorder is not None:
        extra = {} if size is None else {"size": size}
        recorder(Path(path), True, expected, **extra)
        followed = _followed_destination(path, follow, target)
        if followed is not None:
            recorder(followed, True, expected, **extra)


def _followed_destination(
    path: str | os.PathLike[str], follow: bool, target: Path | None
) -> Path | None:
    if target is not None:
        return target
    if follow and os.path.islink(path):
        return Path(os.path.realpath(path))
    return None


def record_after_write(
    path: str | os.PathLike[str], *, follow: bool = False, target: Path | None = None
) -> None:
    """Report that the write to *path* finished, so the journal seals its bytes (#4863).

    *follow* and *target* report a symlink's destination too, as
    :func:`record_before_write` does.
    """
    from apm_cli.utils.path_security import forget_named

    forget_named(path)
    after = _after
    if after is not None:
        after(Path(path))
        followed = _followed_destination(path, follow, target)
        if followed is not None:
            after(followed)


def record_before_mkdir(path: str | os.PathLike[str]) -> None:
    """Record *path* before it is created as a directory; an existing one is kept as is."""
    _refuse_foreign_link(path)
    recorder = _recorder
    if recorder is not None:
        recorder(Path(path), False, _DIR)


def mkdir(path: Path, *, parents: bool = False, exist_ok: bool = False, mode: int = 0o777) -> None:
    """Create the directory *path* through the seam (skipped while planning).

    A directory that already exists (not a link) is left as it is and changes
    nothing, so it is neither journaled nor sealed: sealing it would fingerprint
    its whole tree, once per caller, though every write below it seals its own
    entry.
    """
    if _previewing:
        return
    if _planning:
        return
    if exist_ok and _is_real_dir(path):
        return
    record_before_mkdir(path)
    path.mkdir(mode=mode, parents=parents, exist_ok=exist_ok)
    record_after_write(path)


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def write_text_lf(path: Path, data: str) -> None:
    """:func:`apm_cli.utils.atomic_io.write_text_lf` through the seam.

    A frozen user-scope install keeps a file an earlier link spelling wrote
    (``retired_renders.keeps_link_spelling``, #7410): agents (Codex ``.toml`` ones too)
    and commands as well as skills, through the one owner.
    """
    if _previewing:
        return
    expected = _text_hash(data, lf=True)  # also the content hash the lock records (LF text)
    if _kept_as_earlier_spelling(Path(path), data, expected):
        return
    record_before_write(path, expected=expected, size=_text_size(data, lf=True))
    atomic_io.write_text_lf(path, data)
    record_after_write(path)


def _kept_as_earlier_spelling(path: Path, data: str, data_hash: str) -> bool:
    from apm_cli.install.retired_renders import LINK_SPELLING_SUFFIXES, keeps_link_spelling

    if path.suffix not in LINK_SPELLING_SUFFIXES:
        return False

    return keeps_link_spelling(path, data, data_hash)


def atomic_write_text(path: Path, data: str, **kwargs: Any) -> None:
    """:func:`apm_cli.utils.atomic_io.atomic_write_text` through the seam."""
    if _previewing:
        return
    lf = kwargs.get("normalize_line_endings", True)
    # A -g write through a user's link changes the target's bytes: journal them too,
    # at the target the held site verified, which is where the write lands.
    with atomic_io.holding_link_site(Path(path)) as site:
        target = site.target if site is not None else None
        record_before_write(
            path,
            expected=_text_hash(data, lf=lf),
            size=_text_size(data, lf=lf),
            walked_at_publish=True,
            target=target,
        )
        atomic_io.atomic_write_text(path, data, **kwargs)
        record_after_write(path, target=target)


def _encoded_text(data: str, encoding: str, newline: str | None) -> bytes:
    """The bytes ``Path.write_text(data, encoding=, newline=)`` writes."""
    ending = os.linesep if newline is None else newline
    if ending not in ("", "\n"):
        data = data.replace("\n", ending)
    return data.encode(encoding)


def write_text(
    path: Path, data: str, *, encoding: str = "utf-8", newline: str | None = None
) -> None:
    """``Path.write_text`` through the seam (``newline=""`` keeps *data*'s line endings)."""
    if _previewing:
        return
    expected = _text_hash(data, encoding=encoding, newline=newline)
    with atomic_io.holding_link_site(Path(path)) as site:
        if site is None:
            record_before_write(path, follow=True, expected=expected)
            path.write_text(data, encoding=encoding, newline=newline)
            record_after_write(path, follow=True)
            return
        # A -g write through a user's link: in place, in the directory its verdict judged.
        record_before_write(path, expected=expected, target=site.target)
        atomic_io.write_in_place(site, _encoded_text(data, encoding, newline))
        record_after_write(path, target=site.target)


def write_json_config(path: Path, data: Any, **kwargs: Any) -> bool:
    """:func:`apm_cli.utils.json_config.write_json_config` through the seam."""
    if _previewing:
        return True
    from apm_cli.utils.json_config import json_config_text
    from apm_cli.utils.json_config import write_json_config as _write

    text = json_config_text(
        path, data, default_trailing_newline=kwargs.get("default_trailing_newline", True)
    )
    with atomic_io.holding_link_site(Path(path)) as site:
        target = site.target if site is not None else None
        record_before_write(
            path,
            expected=_text_hash(text),
            size=_text_size(text, lf=False),
            walked_at_publish=True,
            target=target,
        )
        written = _write(path, data, **kwargs)
        record_after_write(path, target=target)
    return written


def open_for_write(path: Path, mode: str = "w", **kwargs: Any) -> IO[Any]:
    """``open(path, mode)`` for writing, through the seam."""
    if _previewing:
        return open(os.devnull, mode, **kwargs)
    with atomic_io.holding_link_site(Path(path)) as site:
        if site is None:
            record_before_write(path, follow=True)
            return _SealOnClose(open(path, mode, **kwargs), path)
        # A -g write through a user's link: opened in the directory its verdict judged.
        record_before_write(path, target=site.target)
        return _SealOnClose(atomic_io.open_at_site(site, mode, **kwargs), path, site.target)


def copy2(source: Path, destination: Path) -> Path:
    """``shutil.copy2`` through the seam, replacing the destination atomically (#4691).

    A member of a sealed image (#5838) is copied only from its verified bytes.
    """
    if _previewing:
        return destination
    from apm_cli.utils.sealed_probe import verified_bytes

    verified = verified_bytes(source)
    if verified is not None:  # deploy only the bytes that were verified
        return _copy2_bytes(source, destination, verified)
    record_before_write(
        destination,
        follow=True,
        expected=_file_hash(source),
        size=_file_size(source),
        walked_at_publish=True,
    )
    copied = atomic_io.atomic_copy(source, destination, metadata=True)
    record_after_write(destination, follow=True)
    return copied


def _copy2_bytes(source: Path, destination: Path, data: bytes, *, metadata: bool = True) -> Path:
    """``copy2`` that writes *data* (*source*'s verified content), with *source*'s
    metadata unless *metadata* is False (``copyfile``)."""
    from apm_cli.utils.content_hash import exact_hash_of_bytes

    record_before_write(
        destination,
        follow=True,
        expected=exact_hash_of_bytes(data),
        size=len(data),
        walked_at_publish=True,
    )
    copied = atomic_io.atomic_copy(source, destination, metadata=metadata, data=data)
    record_after_write(destination, follow=True)
    return copied


def copyfile(source: Path, destination: Path) -> Path:
    """``shutil.copyfile`` through the seam, replacing the destination atomically (#4691).

    A member of a sealed image (#5838) is copied only from its verified bytes.
    """
    if _previewing:
        return destination
    from apm_cli.utils.sealed_probe import verified_bytes

    verified = verified_bytes(source)
    if verified is not None:
        return _copy2_bytes(source, destination, verified, metadata=False)
    record_before_write(
        destination,
        follow=True,
        expected=_file_hash(source),
        size=_file_size(source),
        walked_at_publish=True,
    )
    copied = atomic_io.atomic_copy(source, destination, metadata=False)
    record_after_write(destination, follow=True)
    return copied


def rename(source: Path, destination: Path) -> None:
    """``os.rename`` through the seam: both paths change."""
    if _previewing:
        return
    record_before_write(source, expected=_ABSENT)
    record_before_write(destination, expected=_file_hash(source))
    release_held(source)
    release_held(destination)
    os.rename(source, destination)
    record_after_write(source)
    record_after_write(destination)


def chmod(path: Path, mode: int) -> None:
    """``os.chmod`` through the seam: the mode is part of what the journal seals (#4863)."""
    if _previewing:
        return
    record_before_write(path, expected=_file_hash(path))
    os.chmod(path, mode)
    record_after_write(path)


_PINNED: contextvars.ContextVar[Any] = contextvars.ContextVar("write_seam_pinned", default=None)


@contextmanager
def pinned_deletes(root: Path | None = None) -> Iterator[None]:
    """Deletes in this block run relative to directories pinned once (R-198u).

    On posix, :func:`unlink` and :func:`rmdir` reach each parent by one
    no-follow descent (:class:`~apm_cli.utils.path_security.PinnedDirs`) and
    delete relative to its held descriptor: under ``-g`` instead of re-walking
    HOME to the path per delete, at project scope below *root* (the deploy
    root). Windows (no dir_fd) keeps the path operations. Every descriptor
    closes on exit, exceptions included.
    """
    from apm_cli.utils.path_security import (
        PinnedDirs,
        pinned_deletes_supported,
    )

    if _PINNED.get() is not None or not pinned_deletes_supported():
        yield
        return
    # Decided per delete, not here: the -g link roots may be entered later.
    pins = PinnedDirs(root)
    token = _PINNED.set(pins)
    try:
        yield
    finally:
        _PINNED.reset(token)
        pins.close()


def pinning_deletes(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Run *fn* (second argument or ``project_root``: the deploy root) inside :func:`pinned_deletes`."""
    import functools

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        root = kwargs.get("project_root", args[1] if len(args) > 1 else None)
        with pinned_deletes(root if isinstance(root, Path) else None):
            return fn(*args, **kwargs)

    return wrapped


def _pinned_parent(path: Path) -> tuple[int, str] | None:
    pins = _PINNED.get()
    return None if pins is None else pins.parent_fd(path)


def unlink(path: Path, *, missing_ok: bool = False) -> None:
    """``Path.unlink`` through the seam."""
    if _previewing:
        return
    pinned = _pinned_parent(path)
    record_before_write(path, expected=_ABSENT, walked_at_publish=pinned is not None)
    if pinned is None:
        path.unlink(missing_ok=missing_ok)
    else:
        try:
            os.unlink(pinned[1], dir_fd=pinned[0])
        except FileNotFoundError:
            if not missing_ok:
                raise
    record_after_write(path)


def rmdir(path: Path) -> None:
    """``Path.rmdir`` through the seam."""
    if _previewing:
        return
    pinned = _pinned_parent(path)
    record_before_write(path, expected=_ABSENT, walked_at_publish=pinned is not None)
    release_held(path)
    if pinned is None:
        path.rmdir()
    else:
        os.rmdir(pinned[1], dir_fd=pinned[0])
    record_after_write(path)


def rmtree(path: Path, **kwargs: Any) -> None:
    """``shutil.rmtree`` through the seam."""
    if _previewing:
        return
    record_before_write(path, expected=_ABSENT)
    release_held(path)
    shutil.rmtree(path, **kwargs)
    record_after_write(path)


def _text_hash(data: str, **kwargs: Any) -> str:
    from apm_cli.utils.content_hash import text_write_hash

    return text_write_hash(data, **kwargs)


def _text_size(data: str, *, lf: bool) -> int:
    from apm_cli.utils.content_hash import text_write_size

    return text_write_size(data, lf=lf)


def _file_size(source: Path) -> int | None:
    try:
        return os.stat(source).st_size if os.path.isfile(source) else None
    except OSError:
        return None


def _file_hash(source: Path) -> str:
    """What a copy or move of *source* leaves: its content hash, a directory, or nothing."""
    from apm_cli.utils.content_hash import compute_exact_file_hash

    if os.path.isdir(source) and not os.path.islink(source):
        return _DIR
    try:
        return compute_exact_file_hash(source) if os.path.isfile(source) else _ABSENT
    except OSError:
        return _ABSENT


class _SealOnClose:
    """A file opened through the seam: closing it reports the finished write."""

    def __init__(self, handle: IO[Any], path: Path, target: Path | None = None) -> None:
        self._handle = handle
        self._path = path
        self._target = target

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)

    def __enter__(self) -> _SealOnClose:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        closed = self._handle.closed
        self._handle.close()
        if not closed:
            record_after_write(self._path, follow=self._target is None, target=self._target)
