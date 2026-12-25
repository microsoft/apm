"""Retry-aware file operations for cross-platform reliability.

On Windows, antivirus and endpoint-protection software (e.g. Symantec,
Windows Defender) briefly lock files while scanning them in temp
directories.  This causes ``[WinError 32] The process cannot access the
file because it is being used by another process`` during ``apm install``.

This module provides drop-in replacements for :func:`shutil.rmtree`,
:func:`shutil.copytree`, :func:`shutil.copy2`, and :meth:`Path.replace`
that transparently retry on transient lock errors with exponential backoff.

Design
------
* ``_is_transient_lock_error`` -- single predicate for classifying OSError.
* ``_retry_on_lock`` -- generic retry loop (not a decorator, because
  cleanup-between-retries varies per operation).
* ``robust_rmtree`` / ``robust_copytree`` / ``robust_copy2`` /
  ``robust_replace`` -- public API.
"""

from __future__ import annotations

import errno
import functools
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from apm_cli.utils.paths import (
    WINDOWS_LONG_PATH_THRESHOLD,
    WINDOWS_MAX_PATH,
    extended_length_path,
)
from apm_cli.utils.realpath_win import release_held
from apm_cli.utils.user_link_policy import strict_user_links

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Defaults -- tuned for AV scan locks (sub-second to ~3 s total wait)
# ---------------------------------------------------------------------------
_DEFAULT_MAX_RETRIES: int = 5
_DEFAULT_INITIAL_DELAY: float = 0.1  # seconds
_DEFAULT_MAX_DELAY: float = 2.0  # seconds
_DEFAULT_BACKOFF_FACTOR: float = 2.0


def _retry_sleep(seconds: float) -> None:
    """Wait before retrying a transient file operation.

    The single retry-wait seam: tests patch this instead of the process-wide
    ``time.sleep``, which would also record sleeps from unrelated threads.
    """
    time.sleep(seconds)


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


def _is_transient_lock_error(exc: OSError) -> bool:
    """Return True if *exc* looks like a transient file-lock error.

    Windows
    -------
    * ``winerror 32`` -- ERROR_SHARING_VIOLATION (another process has the
      file open).  This is the canonical AV-scan lock.
    * ``winerror 5`` -- ERROR_ACCESS_DENIED.  Raised by some endpoint
      protection tools that temporarily deny access during scanning.
      Only treated as transient on Windows where ``winerror`` is set;
      on Unix EACCES is almost always a real permission problem.

    Unix
    ----
    * ``errno.EBUSY`` -- device or resource busy (e.g. NFS silly-rename,
      mount point).  Rare but retriable.
    """
    if sys.platform == "win32":
        winerror = getattr(exc, "winerror", None)
        if winerror in (32, 5):
            return True
    return getattr(exc, "errno", None) == errno.EBUSY


def _is_sharing_violation(exc: OSError) -> bool:
    """True for a Windows ERROR_SHARING_VIOLATION (winerror 32) only."""
    return sys.platform == "win32" and getattr(exc, "winerror", None) == 32


def retry_on_sharing_violation(operation: Callable[[], T], description: str) -> T:
    """Run a file removal, retrying only a Windows sharing violation.

    Uses the same bounded backoff as ``robust_rmtree``; any other error, and
    any platform other than Windows, raises on the first failure. Callers that
    must re-prove authority to delete put that check inside *operation*, which
    runs again before every retry.
    """
    return _retry_on_lock(operation, description, is_retryable=_is_sharing_violation)


# EEXIST matches only when a non-directory ancestor is found below the root.
# ENOENT covers Windows, where a file standing in for a parent directory
# surfaces as ERROR_PATH_NOT_FOUND instead of ENOTDIR.
_OBSTRUCTION_ERRNOS = frozenset({errno.EISDIR, errno.ENOTDIR, errno.EEXIST, errno.ENOENT})


_SPECIAL_KINDS = (
    (stat.S_ISFIFO, "a named pipe"),
    (stat.S_ISSOCK, "a socket"),
    (stat.S_ISCHR, "a device"),
    (stat.S_ISBLK, "a device"),
)


def special_file_message(path: Path, *, package: Path | None = None) -> str | None:
    """Install's refusal of a named pipe, socket or device at *path*, or ``None`` (#7554).

    One ``stat``, which never opens *path*: any other file, or none, is not refused here.
    The one owner of the kind, the shown path and the remedy for every path install reads
    or writes; the sentence is compile's (``special_file_refusal``). The remedy never
    repeats the packages and options the user gave: their values can hold secrets.

    In a *package* source whose links lead to *path*, the refusal names one of them too and
    the remedy replaces the file: moved aside, it would leave each link dangling.
    """
    found = _special_file(path, package)
    if found is None:
        return None
    from apm_cli.core.remediation import DEPLOYED_PATH_NOT_REGULAR, LINKED_FILE_NOT_REGULAR

    refusal, linked = found
    remedy = LINKED_FILE_NOT_REGULAR.bind(path=linked) if linked else DEPLOYED_PATH_NOT_REGULAR
    return f"{refusal} {remedy.same_command_sentence()}"


def _special_file(path: Path, package: Path | None) -> tuple[str, str | None] | None:
    """The refusal alone, and *path* as shown when a link in *package* leads to it."""
    try:
        mode = os.stat(path).st_mode
    except (OSError, ValueError):
        return None
    if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
        return None
    kind = next((name for test, name in _SPECIAL_KINDS if test(mode)), "a special file")
    from apm_cli.compilation.output_writer import special_file_refusal

    from .diagnostics import printable_ascii_text

    shown = printable_ascii_text(_shown_to_user(Path(os.path.abspath(path))))
    link = _first_link_to(path, package) if package is not None else None
    if link is None:
        return special_file_refusal(shown, "install", f"it is {kind}"), None
    chain = f"{printable_ascii_text(_shown_to_user(Path(os.path.abspath(link))))} -> {shown}"
    return special_file_refusal(chain, "install", f"it is {kind}"), shown


def _first_link_to(path: Path, package: Path) -> Path | None:
    """The first link below *package*, by path, that leads to *path*. Opens no file."""
    from apm_cli.security.gate import is_vcs_metadata_name

    real, found = os.path.realpath(path), []
    for folder, folders, files in os.walk(package):  # never enters a linked folder
        folders[:] = [name for name in folders if not is_vcs_metadata_name(name)]
        entries = (Path(folder, name) for name in files if not is_vcs_metadata_name(name))
        found += [e for e in entries if e.is_symlink() and os.path.realpath(e) == real]
    return min(found, default=None)


def _shown_to_user(path: Path) -> str:
    """*path* below the working folder, else ``~/`` below HOME, else absolute."""
    cwd, home = Path(os.path.abspath(Path.cwd())), Path(os.path.abspath(Path.home()))
    if path.is_relative_to(cwd) and cwd != home:
        return path.relative_to(cwd).as_posix()
    if path.is_relative_to(home):
        return "~/" + path.relative_to(home).as_posix()
    return path.as_posix()


def refuse_special_file(
    path: Path, *, mode: int | None = None, package: Path | None = None
) -> None:
    """Raise install's refusal when *path* is a named pipe, socket or device (#7554).

    *mode* is the ``st_mode`` a caller already read, so a regular file costs no second ``stat``.
    """
    if mode is not None and (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        return
    message = special_file_message(path, package=package)
    if message is not None:
        from apm_cli.compilation.output_writer import CompiledOutputSpecialFileError

        found = _special_file(path, package)
        raise CompiledOutputSpecialFileError(message, refusal=found[0] if found else None)


def obstructed_path_message(path: Path, root: Path, *, blocker: str) -> str:
    """Name a path whose existing *blocker* ("file"/"directory") stops a write.

    A named pipe, socket or device there is named as what it is instead (#7554).
    """
    from .paths import portable_relpath

    special = special_file_message(path)
    if special is not None:
        return special
    return (
        f"{portable_relpath(path, root)} is a {blocker} that blocks an APM-managed "
        "path. Move it aside, then run the command again."
    )


def _is_directory_obstruction(error: OSError, path: Path, root: Path) -> bool:
    if error.errno == errno.EISDIR:
        return True
    # Windows reports opening a directory as a file with EACCES, not EISDIR.
    # Elsewhere EACCES on a directory is a genuine permission problem.
    return (
        sys.platform == "win32"
        and error.errno == errno.EACCES
        and root in path.parents
        and path.is_dir()
    )


def describe_path_obstruction(error: BaseException, root: Path) -> str | None:
    """Return :func:`obstructed_path_message` when *error* is a path obstruction.

    Covers a directory where a file is written (EISDIR; EACCES on Windows)
    and a file where a directory is needed (ENOTDIR/EEXIST; ENOENT on
    Windows), found by walking up to *root*. Returns ``None`` for any other
    error so callers keep the original text.
    """
    if not isinstance(error, OSError) or not error.filename:
        return None
    path = Path(os.fsdecode(error.filename)).resolve()
    root = root.resolve()
    if _is_directory_obstruction(error, path, root):
        return obstructed_path_message(path, root, blocker="directory")
    if error.errno not in _OBSTRUCTION_ERRNOS:
        return None
    for candidate in (path, *path.parents):
        if candidate == root or root not in candidate.parents:
            break
        if candidate.exists() and not candidate.is_dir():
            return obstructed_path_message(candidate, root, blocker="file")
    return None


# ---------------------------------------------------------------------------
# Retry core
# ---------------------------------------------------------------------------


def _retry_on_lock(
    operation: Callable[[], T],
    description: str,
    *,
    max_retries: int = _DEFAULT_MAX_RETRIES,
    initial_delay: float = _DEFAULT_INITIAL_DELAY,
    max_delay: float = _DEFAULT_MAX_DELAY,
    backoff_factor: float = _DEFAULT_BACKOFF_FACTOR,
    before_retry: Callable[[], None] | None = None,
    is_retryable: Callable[[OSError], bool] | None = None,
) -> T:
    """Execute *operation*, retrying on transient file-lock errors.

    Parameters
    ----------
    operation:
        Zero-arg callable that performs the file operation.
    description:
        Human-readable operation label. It is not emitted because file paths
        may contain secrets.
    max_retries:
        Total attempts = 1 (initial) + *max_retries*.
    initial_delay:
        Sleep before first retry, in seconds.
    max_delay:
        Upper bound on sleep, in seconds.
    backoff_factor:
        Multiply delay by this after each retry.
    before_retry:
        Optional cleanup to run before each retry (e.g. remove a partial
        copytree destination).  Exceptions here are suppressed.
    is_retryable:
        Error classifier; defaults to ``_is_transient_lock_error``.

    Returns
    -------
    Whatever *operation* returns on success.

    Raises
    ------
    OSError
        The original exception, if all retries are exhausted.
    """
    delay = initial_delay
    last_exc: OSError | None = None
    classify = is_retryable or _is_transient_lock_error

    for attempt in range(1 + max_retries):
        try:
            return operation()
        except OSError as exc:
            last_exc = exc
            if not classify(exc) or attempt == max_retries:
                raise
            _debug_file_op(
                f"Transient file lock (attempt {attempt + 1}/{max_retries}); "
                f"retrying in {delay:.2f}s"
            )
            release_held()  # a racing hold must never outlast the retries
            if before_retry is not None:
                try:  # noqa: SIM105
                    before_retry()
                except OSError:
                    pass
            _retry_sleep(delay)
            delay = min(delay * backoff_factor, max_delay)

    # Unreachable: the loop always returns or raises on the last attempt.
    # This guard satisfies type-checkers that analyse control-flow.
    raise last_exc  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Debug output (matches github_downloader._debug pattern)
# ---------------------------------------------------------------------------


def _debug_file_op(message: str) -> None:
    """Print debug message when APM_DEBUG is set."""
    if os.environ.get("APM_DEBUG"):
        print(f"[DEBUG] {message}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Read-only callback for rmtree
# ---------------------------------------------------------------------------


def is_link(path: str) -> bool:
    """Whether *path* is a symlink or a Windows junction (never its target).

    One ``lstat``, classified by :func:`apm_cli.utils.path_security.is_link_stat`:
    a junction is a name-surrogate reparse point on every Python version, where
    ``os.path.isjunction`` exists only from 3.12. A path that cannot be read is no link.
    """
    from .path_security import is_link_stat  # path_security imports this module

    try:
        return is_link_stat(os.lstat(path))
    except OSError:
        return False


def _without_trailing_separators(path: str) -> str:
    """*path* without trailing separators or ``.`` parts, so ``"link/./"`` names the link.

    Links are not resolved and ``..`` is kept; a filesystem root (``/``,
    ``C:\\``) is kept as given.
    """
    separators = os.sep + (os.altsep or "")
    current = path
    while True:
        stripped = current.rstrip(separators)
        if not stripped or not os.path.splitdrive(stripped)[1]:
            return current
        head, tail = os.path.split(stripped)
        if tail != "." or not head:
            return stripped
        current = head


def _remove_link(path: str) -> None:
    """Remove the link at *path* itself; its target is never touched."""
    try:
        if os.name == "nt" and os.path.isdir(path):
            os.rmdir(path)  # a directory symlink or junction on Windows
        else:
            os.unlink(path)
    except FileNotFoundError:
        pass


def _chmod_no_follow(path: str, mode: int) -> None:
    """Set *path*'s mode without following a link; refuse where that cannot be guaranteed."""
    try:
        os.chmod(path, mode, follow_symlinks=False)
    except NotImplementedError:
        # Windows before Python 3.13 changes a link's own attribute and
        # offers no follow_symlinks; elsewhere the path became a link.
        if os.name != "nt":
            raise OSError(errno.ELOOP, "refusing to change a link's mode", path) from None
        os.chmod(path, mode)


def _grant_owner_access(path: str) -> bool:
    """Add the owner bits removal needs (``rw`` on a file, ``rwx`` on a directory).

    The other bits are kept, so a directory never becomes write-only.
    Returns whether the mode changed.
    """
    info = os.lstat(path)
    wanted = stat.S_IRWXU if stat.S_ISDIR(info.st_mode) else stat.S_IRUSR | stat.S_IWUSR
    mode = stat.S_IMODE(info.st_mode)
    if mode & wanted == wanted:
        return False
    _chmod_no_follow(path, mode | wanted)
    return True


def _is_walk_lookup(func: Callable) -> bool:
    """Whether *func* is a call the rmtree walk reports that cannot be retried with a path alone.

    Read at call time: a wrapped ``os.unlink`` (an audit hook, a test probe)
    is still a removal and is retried as one.
    """
    return func in (os.open, os.scandir, os.lstat, os.stat, os.close)


def _reached_through_link(root: str, path: str) -> bool:
    """Whether *path* lies outside *root* or its directory is reached through a link.

    The final component is not judged here: a link there is removed itself.
    """
    # Function-local: path_security imports this module.
    from apm_cli.utils.path_security import has_symlink_component

    if os.path.normcase(path) == os.path.normcase(root):
        return False
    return has_symlink_component(Path(root), Path(os.path.dirname(path)))


def _identity(path: str) -> tuple[int, int] | None:
    """The (device, inode) of *path* itself, or ``None`` when it is gone or a link."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return None if stat.S_ISLNK(info.st_mode) else (info.st_dev, info.st_ino)


def _on_readonly_retry(
    func: Callable,
    path: str,
    exc_info: Any,
    *,
    root: str | None = None,
    onerror: Callable | None = None,
    root_identity: tuple[int, int] | None = None,
) -> None:
    """``onerror`` callback: make a read-only entry removable and retry.

    A failed unlink or rmdir is retried once the entry, and its directory when
    that lies inside *root* (the tree being removed), grant the owner access.
    A directory the walk could not open or list (a copy of a read-only source,
    ``d-w-------`` left by an earlier APM) is made searchable and removed again
    with *onerror*. A link is removed itself, never made writable: changing
    its mode would change its target's; its directory inside *root* is made
    writable first, as for any other entry. The retry never follows links below
    the removal root: an entry reached through one is refused, and so is
    every entry once the root is no longer the directory *root_identity*
    recorded before the walk (replaced, for example by a link, mid-walk).
    """
    try:
        if root_identity is not None and _identity(root) != root_identity:
            raise OSError(errno.ELOOP, "refusing to recover through a replaced removal root", path)
        if root is not None and _reached_through_link(root, path):
            # A directory replaced by a link mid-walk: never change a mode or remove through it.
            raise OSError(errno.ELOOP, "refusing to follow a link below the removal root", path)
        parent = os.path.dirname(path)
        if root is not None and parent and os.path.normcase(path) != os.path.normcase(root):
            # The guard above proved the parent a real directory inside the tree.
            _grant_owner_access(parent)
        if func is os.path.islink or is_link(path):
            _remove_link(path)  # the link itself: its target is never followed or changed
            return
        if not _is_walk_lookup(func):
            _grant_owner_access(path)
            func(path)
            return
        error = exc_info[1] if exc_info else None
        if os.path.isdir(path) and _grant_owner_access(path):
            # Without a known root, the directory being entered bounds the recovery.
            retry = functools.partial(
                _on_readonly_retry,
                root=path if root is None else root,
                root_identity=_identity(path) if root is None else root_identity,
            )
            release_held(path)
            shutil.rmtree(path, onerror=onerror or retry)
            return
        if isinstance(error, OSError):
            if getattr(error, "winerror", None) is not None or error.filename == path:
                raise error  # a Windows lock keeps its winerror for the retry classifier
            raise OSError(error.errno, error.strerror, path) from error
        raise OSError(errno.EACCES, os.strerror(errno.EACCES), path)
    except FileNotFoundError:
        pass


def _removal_error(error: OSError) -> OSError:
    """Name the permission problem an unremovable entry hit, keeping errno and path."""
    if not isinstance(error, PermissionError) or getattr(error, "winerror", None):
        return error  # a Windows lock keeps its winerror for the retry classifier
    detail = (
        f"{error.strerror or 'Permission denied'} (cannot remove it: make it and its "
        "parent directory writable by the current user)"
    )
    removal = PermissionError(error.errno, detail, error.filename)
    removal.__cause__ = error
    return removal


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def robust_rmtree(
    path: Path | str,
    *,
    ignore_errors: bool = False,
    max_retries: int = _DEFAULT_MAX_RETRIES,
) -> None:
    """Remove a directory tree, retrying on transient lock errors.

    Handles read-only files (git pack/index) via an ``onerror`` callback
    and retries the full ``rmtree`` on transient lock errors.

    Parameters
    ----------
    path:
        Directory to remove.
    ignore_errors:
        If True, suppress any ``OSError`` after retries are exhausted
        (matches the existing ``_rmtree`` behaviour in github_downloader).
    max_retries:
        Maximum retry attempts for transient lock errors.
    """
    release_held(path)  # a held directory would block this delete on Windows
    path_s = _without_trailing_separators(str(path))

    def _do_rmtree() -> None:
        # One lstat answers both "is the root a link" and the root's identity (S8).
        try:
            info: os.stat_result | None = os.lstat(path_s)
        except OSError:
            info = None
        isjunction = getattr(os.path, "isjunction", None)
        if (info is not None and stat.S_ISLNK(info.st_mode)) or (
            isjunction is not None and isjunction(path_s)
        ):
            # A link root is removed itself: never descended, never made writable.
            _remove_link(path_s)
            return
        failures: list[OSError] = []
        # Recovery is anchored to this directory.
        root_identity = None if info is None else (info.st_dev, info.st_ino)

        def recover_or_record(func: Callable, failed_path: str, exc_info: Any) -> None:
            try:
                _on_readonly_retry(
                    func,
                    failed_path,
                    exc_info,
                    root=path_s,
                    onerror=recover_or_record,
                    root_identity=root_identity,
                )
            except OSError as exc:
                failures.append(exc)

        shutil.rmtree(path_s, onerror=recover_or_record)
        if failures:
            # Finish independent removals, but never report a partial tree as removed.
            raise _removal_error(failures[0])

    try:
        _retry_on_lock(_do_rmtree, f"rmtree {path_s}", max_retries=max_retries)
    except OSError:
        if not ignore_errors:
            raise


def _reflink_copy_file(src: str, dst: str, *, follow_symlinks: bool = True) -> str:
    """``shutil.copy2`` work-alike that tries a reflink clone first.

    Falls through to ``shutil.copy2`` when the clone fails for any
    reason. The fallback path is always executed when reflinks are
    unsupported on the destination filesystem (cached per ``st_dev``)
    or when ``APM_NO_REFLINK`` is set.

    Used as the ``copy_function`` argument to :func:`shutil.copytree` so
    every regular file in a tree benefits from copy-on-write when
    available. Symlinks and special files are routed straight to
    ``shutil.copy2`` because clone primitives only target regular files.
    """
    from .reflink import clone_file

    try:
        if follow_symlinks and not os.path.islink(src):
            if clone_file(src, dst):
                shutil.copystat(src, dst, follow_symlinks=follow_symlinks)
                return dst
    except OSError:
        # Defensive: clone_file is documented as never-raises but the
        # underlying ctypes/ioctl path could surface an os-level error.
        pass
    return shutil.copy2(src, dst, follow_symlinks=follow_symlinks)


class _LinkCopyRelease:
    """``copytree(symlinks=True)`` ``ignore`` hook: link-free proofs under *dst* never outlive a link.

    Before copytree writes a directory listing that holds a link, the hook
    releases *dst* (``release_held`` drops the proofs there), so a resolve in
    flight cannot publish a proof that misses the link; :meth:`settle` releases
    once more after the copy, so no proof taken while links were being written
    survives them (R4). A tree without links pays one ``scandir`` per directory
    and releases nothing.
    """

    def __init__(self, dst: str, ignore: Any) -> None:
        self._dst = dst
        self._ignore = ignore
        self.saw_link = False

    def __call__(self, directory: str, names: list[str]) -> Any:
        with os.scandir(directory) as entries:
            if any(entry.is_symlink() for entry in entries):
                self.saw_link = True
                release_held(self._dst)
        return self._ignore(directory, names) if self._ignore is not None else set()

    def settle(self) -> None:
        if self.saw_link:
            release_held(self._dst)


def robust_copytree(
    src: Path | str,
    dst: Path | str,
    *,
    symlinks: bool = False,
    ignore: Any = None,
    dirs_exist_ok: bool = False,
    max_retries: int = _DEFAULT_MAX_RETRIES,
) -> Path:
    """Copy a directory tree, retrying on transient lock errors.

    Per-file copies attempt a copy-on-write reflink clone first
    (transparent on filesystems that support it) and fall back to
    ``shutil.copy2`` otherwise.

    On retry, any partial destination is removed first (clean-slate),
    unless *dirs_exist_ok* is True.

    Parameters
    ----------
    src, dst:
        Source and destination paths (same semantics as ``shutil.copytree``).
    symlinks:
        Preserve symlinks instead of following them.
    ignore:
        ``shutil.copytree`` ignore callable (e.g. ``shutil.ignore_patterns``).
    dirs_exist_ok:
        Passed through to ``shutil.copytree``.  When False (default),
        partial destinations are cleaned up before retry.
    max_retries:
        Maximum retry attempts for transient lock errors.

    Returns
    -------
    Path to the destination directory.
    """
    src_s, dst_s = str(src), str(dst)
    links = _LinkCopyRelease(dst_s, ignore) if symlinks else None

    def _do_copytree() -> str:
        return shutil.copytree(
            src_s,
            dst_s,
            symlinks=symlinks,
            ignore=links if links is not None else ignore,
            copy_function=_reflink_copy_file,
            dirs_exist_ok=dirs_exist_ok,
        )

    def _cleanup_partial() -> None:
        if not dirs_exist_ok and os.path.isdir(dst_s):
            try:  # noqa: SIM105
                shutil.rmtree(dst_s, onerror=_on_readonly_retry)
            except OSError:
                pass

    result = _retry_on_lock(
        _do_copytree,
        f"copytree {src_s} -> {dst_s}",
        max_retries=max_retries,
        before_retry=_cleanup_partial,
    )
    if links is not None:
        links.settle()
    return Path(result)


def robust_copy_entry(src: Path, dst: Path) -> None:
    """Copy one directory entry without following links; a link is copied as a link.

    The one copy from the git cache into install staging (#7056). On Windows a
    copy whose source or destination reaches 248 characters runs on
    extended-length paths, so it succeeds with ``LongPathsEnabled`` off, as the
    git checkout it copies did. Cost: on Windows only, one walk of the source
    entry (its names, no file reads) per top-level entry of a package; POSIX
    copies as before, with no walk.
    """
    if os.name == "nt" and _reaches_long_path(src, dst):
        release_held(dst)  # holds are keyed by the plain spelling
        src, dst = Path(extended_length_path(src)), Path(extended_length_path(dst))
    try:
        _copy_entry(src, dst)
    except (OSError, shutil.Error) as exc:
        longest = _longest_path(exc)
        if os.name == "nt" and longest >= WINDOWS_MAX_PATH:
            raise OSError(errno.ENAMETOOLONG, long_path_copy_message(longest)) from exc
        raise


def _copy_entry(src: Path, dst: Path) -> None:
    if src.is_symlink():
        release_held(dst)
        os.symlink(os.readlink(src), dst, target_is_directory=src.is_dir())
    elif src.is_dir():
        robust_copytree(src, dst, symlinks=True)
    else:
        robust_copy2(src, dst)


def _reaches_long_path(src: Path, dst: Path) -> bool:
    """Whether a copy of *src* to *dst* touches a path of 248+ characters (Windows)."""
    base = max(len(os.path.abspath(src)), len(os.path.abspath(dst)))
    if base >= WINDOWS_LONG_PATH_THRESHOLD:
        return True
    if not src.is_dir() or src.is_symlink():
        return False
    root = extended_length_path(src)
    for directory, subdirs, names in os.walk(root):
        relative = len(directory) - len(root)
        for name in (*subdirs, *names):
            if base + relative + 1 + len(name) >= WINDOWS_LONG_PATH_THRESHOLD:
                return True
    return False


def _longest_path(exc: BaseException) -> int:
    """The longest path a failed copy names (``shutil.Error`` lists one tuple per file)."""
    paths: list[str] = [p for p in (getattr(exc, "filename", None),) if isinstance(p, str)]
    if isinstance(exc, shutil.Error) and exc.args and isinstance(exc.args[0], list):
        for entry in exc.args[0]:
            paths += [str(p) for p in entry[:2]] if isinstance(entry, tuple) else []
    return max((len(p.removeprefix("\\\\?\\")) for p in paths), default=0)


def long_path_copy_message(longest: int) -> str:
    """Why a copy from the git cache failed at a long path, and how to clear it (#7056)."""
    return (
        f"a path of {longest} characters exceeds the Windows MAX_PATH limit "
        f"({WINDOWS_MAX_PATH}). Enable long paths (set HKLM\\SYSTEM\\CurrentControlSet\\"
        "Control\\FileSystem LongPathsEnabled to 1), or set APM_CACHE_DIR to a shorter "
        "directory such as C:\\apm-cache, then run the command again."
    )


def robust_copy2(
    src: Path | str,
    dst: Path | str,
    *,
    max_retries: int = _DEFAULT_MAX_RETRIES,
) -> Path:
    """Copy a single file with metadata, retrying on transient lock errors.

    Parameters
    ----------
    src, dst:
        Source and destination paths (same semantics as ``shutil.copy2``).
    max_retries:
        Maximum retry attempts for transient lock errors.

    Returns
    -------
    Path to the destination file.
    """
    src_s, dst_s = str(src), str(dst)

    def _do_copy2() -> str:
        return _reflink_copy_file(src_s, dst_s)

    result = _retry_on_lock(
        _do_copy2,
        f"copy2 {src_s} -> {dst_s}",
        max_retries=max_retries,
    )
    return Path(result)


def robust_replace(
    src: Path | str,
    dst: Path | str,
    *,
    max_retries: int = _DEFAULT_MAX_RETRIES,
) -> Path:
    """Atomically rename *src* to *dst*, retrying on transient lock errors.

    A failed rename moves nothing, so each retry repeats the same atomic
    operation. Persistent errors re-raise the original exception unchanged.

    Parameters
    ----------
    src, dst:
        Source and destination paths (same semantics as :meth:`Path.replace`).
    max_retries:
        Maximum retry attempts for transient lock errors.

    Returns
    -------
    Path to the destination.
    """
    src_p, dst_p = Path(src), Path(dst)
    release_held(src_p)  # a held directory would block this rename on Windows
    release_held(dst_p)
    return _retry_on_lock(
        lambda: src_p.replace(dst_p),
        f"replace {src_p} -> {dst_p}",
        max_retries=max_retries,
    )


# Every rmtree callback, including robust_copytree's partial cleanup that
# calls shutil.rmtree directly, sees links strictly: deletion never goes
# through a -g user link (S113). Bound here so callers resolve it at call time.
_on_readonly_retry = strict_user_links(_on_readonly_retry)
