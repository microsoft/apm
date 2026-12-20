"""Cross-process serialization for one mutable APM workspace."""

from __future__ import annotations

import contextlib
import errno
import inspect
import logging
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from functools import wraps
from pathlib import Path
from typing import Any, TypeVar

from filelock import FileLock, Timeout

from apm_cli.core.scope import ensure_apm_home, get_apm_home
from apm_cli.utils.path_security import has_symlink_component

LIFECYCLE_LOCK_TIMEOUT = 120.0
_LIFECYCLE_LOCK_NAME = ".apm-lifecycle.lock"
# Set in a lifecycle script's environment while the APM command running it
# holds the lifecycle lock: a nested trust change there can only time out (#6460).
LIFECYCLE_LOCK_HOLDER_ENV = "APM_LIFECYCLE_LOCK_HOLDER"

_locks: weakref.WeakValueDictionary[tuple[int, Path], FileLock] = weakref.WeakValueDictionary()
_locks_guard = threading.Lock()
_T = TypeVar("_T")
_log = logging.getLogger(__name__)


class LifecycleBusyError(RuntimeError):
    """Raised when another APM state mutation owns the lifecycle lock."""


def _reject_symlinked_lock(base: Path, lock_path: Path) -> None:
    if has_symlink_component(base, lock_path.absolute()):
        raise LifecycleBusyError(
            f"Refusing symlinked lifecycle lock path: {lock_path}. "
            "Replace the symlink with a regular directory or file, then retry."
        )


def _validate_lifecycle_lock_path(lock_path: Path) -> None:
    """Reject a lock path with a linked component below the APM home folder.

    The home folder itself may be a link (a dotfiles ``~/.apm``, or ``APM_HOME``
    naming a link or a path through one); installs write through it (#7284).
    """
    _reject_symlinked_lock(get_apm_home().absolute(), lock_path)


def _process_lock(lock_path: Path) -> FileLock:
    key = (os.getpid(), lock_path)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = FileLock(str(lock_path), timeout=LIFECYCLE_LOCK_TIMEOUT)
            _locks[key] = lock
        return lock


def lifecycle_lock() -> FileLock:
    """Return the process-reentrant lock for APM metadata under ``APM_HOME``."""
    lock_path = get_apm_home() / _LIFECYCLE_LOCK_NAME
    _validate_lifecycle_lock_path(lock_path)
    return _process_lock(lock_path)


def deployment_root_lock() -> FileLock:
    """Return the process-reentrant OS-user lock that serializes every ``APM_HOME``.

    Processes with different ``APM_HOME`` values still share projects, harness
    directories and the ``--global`` installation identity under the OS home,
    so they must not mutate concurrently.  The lock lives beside that identity
    in ``~/.apm-local/`` rather than in any APM home.
    """
    from apm_cli.core.deployment_ledger import LOCAL_STATE_DIR

    home = Path.home()
    lock_path = home / LOCAL_STATE_DIR / _LIFECYCLE_LOCK_NAME
    _reject_symlinked_lock(home.absolute(), lock_path)
    return _process_lock(lock_path)


class LifecycleLockHandle:
    """One acquisition of the deployment-root and metadata locks, released together."""

    def __init__(self, deployment: FileLock, metadata: FileLock) -> None:
        from apm_cli.integration.skill_discovery import begin_discovery_run

        self._deployment = deployment
        self._metadata = metadata
        self.lock_file = metadata.lock_file
        # One locked operation walks each package for skills once (#5990).
        begin_discovery_run()
        self._discovery_run = True

    @property
    def is_locked(self) -> bool:
        return self._metadata.is_locked

    @property
    def lock_counter(self) -> int:
        return self._metadata.lock_counter

    def release(self) -> None:
        """Release the metadata lock, then the deployment-root lock."""
        try:
            self._metadata.release()
        finally:
            self._deployment.release()
            if self._discovery_run:
                from apm_cli.integration.skill_discovery import end_discovery_run

                self._discovery_run = False
                end_discovery_run()


def _try_acquire(lock: FileLock, validate: Callable[[Path], None]) -> bool:
    """Take *lock* if it is free now: one try, never a wait and never a print."""
    Path(lock.lock_file).parent.mkdir(parents=True, exist_ok=True)
    validate(Path(lock.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return False
    return True


def _acquire_or_wait(
    lock: FileLock,
    timeout: float,
    validate: Callable[[Path], None],
    *,
    hint: str = "",
    nested_command: str | None = None,
) -> None:
    if _try_acquire(lock, validate):
        return
    holder = os.environ.get(LIFECYCLE_LOCK_HOLDER_ENV, "").strip()
    if nested_command and holder:
        raise LifecycleBusyError(
            f"An install, update or compile (process {holder}) is running this command from "
            "one of its lifecycle scripts and holds the lifecycle lock until the script ends. "
            f"Nothing was changed; run '{nested_command}' again after it finishes."
        )
    from apm_cli.utils.console import _rich_info

    _rich_info(
        f"Another APM operation is running; waiting up to {timeout:g}s.",
        symbol="info",
    )
    try:
        lock.acquire(timeout=timeout)
    except Timeout as wait_exc:
        raise LifecycleBusyError(
            f"Another APM operation is still running; waited {timeout:g}s. "
            f"Wait for it to finish or stop it, then retry.{hint} "
            f"Lifecycle lock: {lock.lock_file}"
        ) from wait_exc


_OWNER_SUFFIX = ".owner"
_owned: dict[Path, int] = {}


_CONTENDED = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK})


def _lock_fd(fd: int) -> bool | None:
    """Take an exclusive lock on *fd* without waiting (#6383).

    ``True`` when taken; ``False`` only while another process holds it (msvcrt
    reports that as EACCES or EDEADLK); ``None`` when this filesystem cannot
    lock at all (NFS without lockd: ENOLCK, or EBADF, EINVAL, ...).
    """
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as exc:
        return False if exc.errno in _CONTENDED else None
    return True


def _probe_fd(fd: int) -> bool | None:
    """Whether *fd*'s owner lock is free, without contending with other probes (#6383).

    POSIX takes a shared lock, which only an owner's exclusive lock refuses, so
    readers probing at once never see each other as a live owner. msvcrt has no
    shared lock: a probe is held for an instant, so a refused one is retried
    briefly; one still refused cannot tell an owner from a slow reader, so it is
    ``None`` and the reader fails closed (it reports the unfinished install).
    Values as :func:`_lock_fd`.
    """
    if os.name == "nt":
        for _ in range(_PROBE_TRIES):
            taken = _lock_fd(fd)
            if taken is not False:
                return taken
            time.sleep(_PROBE_PAUSE)
        return None
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as exc:
        return False if exc.errno in _CONTENDED else None
    return True


_PROBE_TRIES = 5
_PROBE_PAUSE = 0.005


def _unlock_fd(fd: int) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)


def hold_record_owner(record: Path) -> None:
    """Hold *record*'s owner lock from before its first write until it is removed (#6383).

    The kernel drops the lock when this process dies, however it dies, so
    :func:`record_owner_alive` answers for this record alone: never for another
    project's operation that holds the lifecycle locks shared across APM homes.
    """
    path = record.with_name(record.name + _OWNER_SUFFIX)
    if path in _owned:
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    taken = _lock_fd(fd)
    if taken is None:  # no locks here: the record has no live owner, so readers fail closed
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()  # leave no stray owner file behind
        _log.debug("No owner lock for %s: this filesystem cannot lock files", record)
        return
    if not taken:
        os.close(fd)
        raise LifecycleBusyError(f"Another APM process owns the install record {record}")
    _owned[path] = fd


def release_record_owner(record: Path) -> None:
    """Drop *record*'s owner lock (held here) and its lock file, once the record is gone."""
    path = record.with_name(record.name + _OWNER_SUFFIX)
    fd = _owned.pop(path, None)
    if fd is not None:
        _unlock_fd(fd)
        os.close(fd)
    with contextlib.suppress(OSError):
        path.unlink()


def record_owner_alive(record: Path) -> bool:
    """Whether the process that wrote *record* still runs: one open and one lock try (#6383).

    The one answer to "is the install that owns this crash record alive". A
    record with no owner lock file (left by an older APM) has no live owner.
    Never creates a file, never waits, prints nothing.
    """
    path = record.with_name(record.name + _OWNER_SUFFIX)
    if path in _owned:
        return True
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        taken = _probe_fd(fd)
        if taken:
            _unlock_fd(fd)
        return taken is False  # only an owner's lock refuses a probe; no locks here fails closed
    finally:
        os.close(fd)


def acquire_lifecycle_lock(
    *, timeout: float = LIFECYCLE_LOCK_TIMEOUT, nested_command: str | None = None
) -> LifecycleLockHandle:
    """Acquire the deployment-root lock, then the metadata lock, or raise a busy error.

    With *nested_command*, a lock held by the command whose lifecycle script
    runs this one is refused at once rather than waited for (#6460).
    """
    deployment = deployment_root_lock()
    metadata = lifecycle_lock()
    home = Path.home().absolute()
    _acquire_or_wait(
        deployment,
        timeout,
        lambda path: _reject_symlinked_lock(home, path),
        hint=" This lock is shared by every APM_HOME for the current OS user.",
        nested_command=nested_command,
    )
    try:
        ensure_apm_home()  # the metadata lock is the first thing APM writes there
        _acquire_or_wait(
            metadata, timeout, _validate_lifecycle_lock_path, nested_command=nested_command
        )
    except BaseException:
        deployment.release()
        raise
    return LifecycleLockHandle(deployment, metadata)


# The click context key the CLI's reader gate leaves for the lock owner (#6383): an
# install that held or awaited the lifecycle lock may have died while this command
# waited for it, so the gate runs again each time this process holds the lock.
_LIFECYCLE_RECHECK = "apm.lifecycle_recheck"


def lifecycle_recheck() -> Callable[[], None] | None:
    """The reader gate's check for the running command, else ``None`` (#6383).

    A thread with no Click context (``compile --watch``'s observer) takes it
    from the command's thread and passes it to :func:`lifecycle_operation`.
    """
    import click

    ctx = click.get_current_context(silent=True)
    return None if ctx is None else ctx.meta.get(_LIFECYCLE_RECHECK)


@contextlib.contextmanager
def lifecycle_operation(
    recheck: Callable[[], None] | None = None, *, nested_command: str | None = None
) -> Iterator[None]:
    """Serialize one complete APM state mutation, gated again once the lock is held."""
    lock = acquire_lifecycle_lock(nested_command=nested_command)
    try:
        check = recheck or lifecycle_recheck()
        if check is not None:
            check()  # the reader gate again, before anything is captured (#6383)
        from apm_cli.deps.previous_user_state import captured_for_command

        # Before the command reads or edits state: the pair a -g rollback restores (#6330).
        with captured_for_command():
            yield
    finally:
        lock.release()


def lifecycle_script_environment() -> dict[str, str]:
    """Return the lock-holder marker for a lifecycle script this process runs (#6460).

    A process that holds no lock (``apm lifecycle test --execute`` run from a
    holder's script) passes on the marker it inherited, so its own scripts are
    still known to run under the holder.
    """
    if not deployment_root_lock().is_locked:
        inherited = os.environ.get(LIFECYCLE_LOCK_HOLDER_ENV, "").strip()
        return {LIFECYCLE_LOCK_HOLDER_ENV: inherited} if inherited else {}
    return {LIFECYCLE_LOCK_HOLDER_ENV: str(os.getpid())}


def serialized_lifecycle_refusing_nested(
    command: str,
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Serialize a callback; run from a lock holder's own script, refuse at once (#6460)."""

    def decorate(run: Callable[..., _T]) -> Callable[..., _T]:
        @wraps(run)
        def wrapped(*args: Any, **kwargs: Any) -> _T:
            with lifecycle_operation(nested_command=command):
                return run(*args, **kwargs)

        return wrapped

    return decorate


def serialized_lifecycle(run: Callable[..., _T]) -> Callable[..., _T]:
    """Serialize a command callback before its first state read."""

    @wraps(run)
    def wrapped(*args: Any, **kwargs: Any) -> _T:
        with lifecycle_operation():
            return run(*args, **kwargs)

    return wrapped


def serialized_lifecycle_unless(
    *read_only_arguments: str,
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Serialize a callback unless any of its named read-only options is true."""

    def decorate(run: Callable[..., _T]) -> Callable[..., _T]:
        signature = inspect.signature(run)

        @wraps(run)
        def wrapped(*args: Any, **kwargs: Any) -> _T:
            arguments = signature.bind_partial(*args, **kwargs).arguments
            if any(arguments.get(name, False) for name in read_only_arguments):
                return run(*args, **kwargs)
            with lifecycle_operation():
                return run(*args, **kwargs)

        return wrapped

    return decorate


def serialized_lifecycle_unless_fresh_preview(
    preview_argument: str,
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Serialize a callback; a preview serializes once lifecycle lock state exists.

    A preview that stages into ``apm_modules`` must not interleave with a
    running operation, yet it never creates lock state under ``APM_HOME``
    (#2549); any operation it could interleave with has created that state.
    """

    def decorate(run: Callable[..., _T]) -> Callable[..., _T]:
        signature = inspect.signature(run)

        @wraps(run)
        def wrapped(*args: Any, **kwargs: Any) -> _T:
            preview = signature.bind_partial(*args, **kwargs).arguments.get(preview_argument)
            if preview and not (get_apm_home() / _LIFECYCLE_LOCK_NAME).exists():
                return run(*args, **kwargs)
            with lifecycle_operation():
                return run(*args, **kwargs)

        return wrapped

    return decorate


def serialized_lifecycle_when(
    mutating_argument: str,
    *,
    unless_argument: str | None = None,
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Serialize a callback only for its state-mutating option path."""

    def decorate(run: Callable[..., _T]) -> Callable[..., _T]:
        signature = inspect.signature(run)

        @wraps(run)
        def wrapped(*args: Any, **kwargs: Any) -> _T:
            arguments = signature.bind_partial(*args, **kwargs).arguments
            mutates = bool(arguments.get(mutating_argument, False))
            exempt = bool(unless_argument and arguments.get(unless_argument, False))
            if not mutates or exempt:
                return run(*args, **kwargs)
            with lifecycle_operation():
                return run(*args, **kwargs)

        return wrapped

    return decorate
