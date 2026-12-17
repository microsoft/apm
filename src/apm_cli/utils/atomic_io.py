"""Atomic file-write primitive for APM.

Writes go to a temp file in the same directory as the target, then are
renamed via :func:`os.replace`. A crash mid-write cannot leave a half-
written destination, and on POSIX the rename is atomic with respect to
concurrent readers.

This is the single canonical implementation; both
``apm_cli.commands._helpers._atomic_write`` (kept as an alias for
backward compatibility with existing tests) and
``apm_cli.compilation.output_writer`` route through here.
"""

import contextlib
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

# Name prefix of the staging file an atomic write creates beside its target.
# A process killed before ``os.replace`` leaves it behind; deploy journal
# replay recognizes it next to a write APM began and never sealed (#5395).
STAGING_PREFIX = "apm-atomic-"
# The whole name ``tempfile.mkstemp`` gives it: the prefix, 8 characters of
# its random sequence, and no suffix.
STAGING_NAME = re.compile(rf"{re.escape(STAGING_PREFIX)}[a-z0-9_]{{8}}")


def umask_file_mode(path: Path) -> int | None:
    """Return the mode a plain ``open()`` would give ``path`` if created now.

    Shared, committed artifacts pass this as ``new_file_mode`` so they do not
    inherit ``mkstemp``'s owner-only 0600. The mode is observed from a
    short-lived probe file in ``path.parent`` rather than by reading the
    umask, because reading it requires changing the process-wide umask, which
    unrelated concurrent file or directory creation would observe. Returns
    ``None`` when ``path`` already exists (its mode is preserved anyway) or
    where ``os.fchmod`` is unavailable, e.g. Windows.
    """
    if not hasattr(os, "fchmod") or path.exists():
        return None
    probe = path.parent / f".apm-mode-probe-{secrets.token_hex(8)}"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except OSError:
        return None
    try:
        return stat.S_IMODE(os.fstat(fd).st_mode)
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(probe)


def publish_target(path: Path, *, walk: bool = True) -> Path:
    """The file an atomic write to *path* replaces (#5578).

    A user-scope (``-g``) command writes through a link the user owns at or
    below a harness root or the Claude profile config (the roots
    ``user_scope_link_policy`` enters): the staged file replaces the link's
    regular-file target and the link stays. APM's own state is never a root.
    Any other link a ``-g`` write meets is refused and named, never replaced.
    Outside ``-g`` the path is returned unchanged; callers keep their refusal.
    A link above *path* that another user owns is refused the same way.
    """
    from apm_cli.utils.path_security import refuse_foreign_user_link

    if walk:  # the check closest to the write; walk=False only asks where it lands
        refuse_foreign_user_link(path.parent)
    if not path.is_symlink():
        return path
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.path_security import followed_user_link, user_link_policy_active

    if not user_link_policy_active():
        return path
    try:
        shown = printable_ascii_text(f"{path} -> {os.readlink(path)}")
    except OSError:
        shown = printable_ascii_text(str(path))
    if not followed_user_link(path):
        raise OSError(
            f"Refusing to replace the link {shown}: -g writes through only links you own "
            "under a harness root. Replace the link with a regular file, then retry."
        )
    resolved = Path(os.path.realpath(path))
    if not resolved.is_file() or resolved.is_symlink():
        raise OSError(
            f"Refusing to replace the link {shown}: it does not resolve to a regular file. "
            "Point it at a file or remove it, then retry."
        )
    return resolved


def _replace_atomic_file(source: str, destination: Path) -> None:
    """Replace one atomic temp file, with a narrow installed-binary test seam."""
    if os.environ.get("APM_TEST_FAIL_LOCK_REPLACE") == "1" and destination.name == "apm.lock.yaml":
        raise OSError("lockfile replace blocked by test")
    os.replace(source, destination)


def atomic_copy(
    source: Path, destination: Path, *, metadata: bool = True, data: bytes | None = None
) -> Path:
    """Copy *source* over *destination* atomically (#4691).

    The bytes are written through the descriptor of a temp file created in the
    destination's directory, which is then renamed over the destination with
    :func:`os.replace`, so a reader sees the old file or the new one, never a
    partial one. The staging path is never reopened, and it is checked to
    still be that same regular file before publication. With *metadata*
    (``shutil.copy2``) the source's mode and times are kept; without it
    (``shutil.copyfile``) an existing destination keeps its mode and a new
    one gets the mode a plain ``open()`` would give it. A symlinked
    destination is replaced at its target, as an in-place copy writes
    through the link. On failure the temp file is removed (made writable
    first, for Windows) and the destination is untouched. *data*, when given,
    is *source*'s content already read (and checked) by the caller: those exact
    bytes are written and the source is not read again.
    """
    target = publish_target(destination)
    if target.is_symlink():
        target = Path(os.path.realpath(destination))
    source_stat = os.stat(source)
    if metadata:
        mode: int | None = stat.S_IMODE(source_stat.st_mode)
    else:
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else umask_file_mode(target)
    fd, tmp_name = tempfile.mkstemp(prefix=STAGING_PREFIX, dir=str(target.parent))
    try:
        try:
            if data is None:
                _stage_copy(source, fd)
            else:
                _stage_bytes(data, fd)
            _stage_metadata(fd, tmp_name, mode, source_stat if metadata else None)
            staged = os.fstat(fd)
            current = os.lstat(tmp_name)
            if (current.st_dev, current.st_ino) != (staged.st_dev, staged.st_ino) or not (
                stat.S_ISREG(current.st_mode)
            ):
                raise OSError(f"Staging file {tmp_name} was replaced before publication")
        finally:
            os.close(fd)
        os.replace(tmp_name, target)
    except BaseException:
        _discard_staging(tmp_name)
        raise
    return destination


def entry_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    """What makes a directory entry the one a caller judged: device, inode, size, times."""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def lstat_identity(path: Path) -> tuple[int, int, int, int, int] | None:
    """:func:`entry_identity` of *path* itself (a link is not followed); None when absent."""
    try:
        return entry_identity(os.lstat(path))
    except FileNotFoundError:
        return None


def entries_identity(*paths: Path) -> tuple:
    """:func:`lstat_identity` of each of *paths*: the entries a caller judged before a write."""
    return tuple(lstat_identity(path) for path in paths)


def refuse_changed(judged: tuple, *paths: Path) -> None:
    """Raise when *paths* are no longer the entries *judged* names: a save landed after the
    caller decided to write, and publishing now would lose it (#6649)."""
    if entries_identity(*paths) != judged:
        raise OSError("it changed while it was being restored, so that newer save was kept")


def _identity_at(name: str, folder_fd: int) -> tuple[int, int, int, int, int] | None:
    try:
        return entry_identity(os.stat(name, dir_fd=folder_fd, follow_symlinks=False))
    except FileNotFoundError:
        return None


def atomic_copy_if_unchanged(
    source: Path, destination: Path, expect: tuple | None, *, data: bytes | None = None
) -> bool:
    """Copy *source* over *destination* only while it is still the entry *expect* names.

    *expect* is the destination's :func:`lstat_identity` when the caller decided
    to write it (None: absent). Where the platform allows, the destination's
    folder is opened without following a link, and the staging file is created,
    checked and renamed through that descriptor, so a folder or file swapped for
    a link after the decision is never written through. The entry is re-checked
    before staging and again right before the rename; on a mismatch nothing is
    published and False is returned. Elsewhere (Windows) the re-check runs on
    the path, then :func:`atomic_copy`. The source's mode and times are kept.
    *data*, when given, is the source's content the caller already read and
    checked: those exact bytes are published and the source is not read again.
    """
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not (nofollow and directory) or os.rename not in os.supports_dir_fd:
        if lstat_identity(destination) != expect:
            return False
        atomic_copy(source, destination, data=data)
        return True
    folder_fd = os.open(destination.parent, os.O_RDONLY | directory | nofollow)
    try:
        name = destination.name
        if _identity_at(name, folder_fd) != expect:
            return False
        source_stat = os.stat(source)
        tmp_name = f"{STAGING_PREFIX}{secrets.token_hex(4)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(tmp_name, flags, 0o600, dir_fd=folder_fd)
        try:
            try:
                if data is None:
                    _stage_copy(source, fd)
                else:
                    _stage_bytes(data, fd)
                _stage_metadata(fd, tmp_name, stat.S_IMODE(source_stat.st_mode), source_stat)
            finally:
                os.close(fd)
            if _identity_at(name, folder_fd) != expect:
                os.unlink(tmp_name, dir_fd=folder_fd)
                return False
            os.replace(tmp_name, name, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=folder_fd)
            raise
    finally:
        os.close(folder_fd)
    return True


def unlink_if_unchanged(path: Path, expect: tuple) -> bool | None:
    """Unlink *path* only while it is still the entry *expect* names (:func:`lstat_identity`).

    Where the platform allows, the parent is opened without following a link,
    the entry is re-checked through that descriptor and unlinked through it, so
    a parent swapped for a link cannot redirect the delete. Returns False (and
    keeps the entry) when it no longer matches; None where descriptors are
    unavailable and the caller's re-checks were the guard (plain unlink).
    """
    # Residual window: O_NOFOLLOW covers only the parent itself. Folders above
    # it are link-checked by the caller just before this open, so a race needs
    # a concurrent writer with access to the checkout's own ancestor folders.
    # Windows fallback (no dir_fd): the caller's re-lstat identity check plus
    # link-free parents, then a plain unlink.
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not (nofollow and directory) or os.unlink not in os.supports_dir_fd:
        os.unlink(path)
        return None
    folder_fd = os.open(path.parent, os.O_RDONLY | directory | nofollow)
    try:
        if _identity_at(path.name, folder_fd) != expect:
            return False
        os.unlink(path.name, dir_fd=folder_fd)
    finally:
        os.close(folder_fd)
    return True


def _stage_copy(source: Path, fd: int) -> None:
    """Copy *source*'s bytes into the open staging descriptor *fd*."""
    with open(source, "rb") as reader:
        while chunk := reader.read(1 << 20):
            view = memoryview(chunk)
            while view:
                view = view[os.write(fd, view) :]


def _stage_bytes(data: bytes, fd: int) -> None:
    """Write *data* into the open staging descriptor *fd*."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _stage_metadata(fd: int, tmp_name: str, mode: int | None, times: os.stat_result | None) -> None:
    """Apply *mode* and the source *times* to the staging file, by descriptor where possible."""
    if times is not None:
        target: int | str = fd if os.utime in os.supports_fd else tmp_name
        os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns))
    if mode is None:
        return
    if hasattr(os, "fchmod"):
        os.fchmod(fd, mode)
    else:
        os.chmod(tmp_name, mode)


def _discard_staging(tmp_name: str) -> None:
    """Remove a staging file, even a read-only one on Windows."""
    with contextlib.suppress(OSError):
        os.chmod(tmp_name, stat.S_IREAD | stat.S_IWRITE)
    with contextlib.suppress(OSError):
        os.unlink(tmp_name)


def normalize_crlf_to_lf(data: str) -> str:
    """Normalize CRLF to LF (leaves bare CR alone, like the drift normalizer).

    Mirrors :func:`apm_cli.utils.normalization._normalize_line_endings` at the
    string level. Combined with ``newline=""`` on the open() call, this keeps
    written bytes platform-independent so deployed-file hashes do not diverge
    between Windows (which would otherwise translate ``\\n`` -> ``\\r\\n``) and
    POSIX.
    """
    return data.replace("\r\n", "\n")


def write_text_lf(path: Path, data: str) -> None:
    """Write ``data`` to ``path`` as UTF-8 with deterministic LF line endings.

    Non-atomic counterpart to :func:`atomic_write_text`. Caller must ensure
    ``path.parent`` exists. ``newline=""`` disables the platform newline
    translation that ``Path.write_text`` performs in text mode, so the on-disk
    bytes (and therefore their content hash) are identical on every OS.
    """
    path.write_text(normalize_crlf_to_lf(data), encoding="utf-8", newline="")
    forget_manifest_parse(path)


def forget_manifest_parse(path: Path) -> None:
    """Drop the parse cache's entry for an apm.yml this process just rewrote.

    The cache (``APMPackage.from_apm_yml``) holds a manifest for the process
    lifetime and requires every rewrite to invalidate it; the writers do it here,
    so a read after any write sees the new file (#6823).
    """
    if Path(path).name == "apm.yml":
        from apm_cli.models.apm_package import invalidate_apm_yml_cache_entry

        invalidate_apm_yml_cache_entry(Path(path))


def _validate_temp_name_fragment(fragment: str, parameter: str) -> None:
    """Reject temp-name fragments that could escape the target directory."""
    if "\x00" in fragment or "/" in fragment or "\\" in fragment or ":" in fragment:
        raise ValueError(f"{parameter} must be a portable filename fragment")


def published_status(path: Path) -> os.stat_result:
    """*path*'s status read on an open descriptor, as :func:`_report_written` reports a
    write: both sides of a write token use one API (on Windows ``stat`` and ``fstat``
    may report different identity fields, #6649)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def _report_written(
    path: Path,
    wrote: os.stat_result | None,
    data: bytes,
    written: Callable[[os.stat_result], None] | None,
) -> None:
    """Report the published file to *written* while *path* still holds what was written.

    Read after the rename, which changes the change time on some filesystems. The
    file is opened once and judged on that descriptor: identical status before and
    after reading it, the inode, mtime and size of the write, and the very bytes it
    wrote. Anything else (an edit since, even same-size with its mtime set back) is
    not this write's.

    Named limit (#6649 review): a save of these very bytes in place, in the instant
    between the rename and this read, is credited to the write. The rename moves the
    change time on some filesystems, so it cannot be compared with *wrote*, and a
    coarse change-time clock gives such a save the rename's own. A save after this
    read moves the recorded token's change time, so it is never the write's.
    """
    if written is None or wrote is None:
        return
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0))
    except OSError:
        return
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size != len(data):
            return  # a FIFO or device swapped in, or other bytes: never read into memory
        chunks, left = [], len(data) + 1  # one byte past the write tells a longer file
        while left > 0 and (chunk := os.read(fd, left)):
            chunks.append(chunk)
            left -= len(chunk)
        after = os.fstat(fd)
    except OSError:
        return
    finally:
        os.close(fd)
    stable = ("st_dev", "st_ino", "st_mtime_ns", "st_ctime_ns", "st_size")
    same = all(getattr(before, f) == getattr(after, f) for f in stable)
    ours = all(getattr(after, f) == getattr(wrote, f) for f in stable if f != "st_ctime_ns")
    if same and ours and stat.S_ISREG(after.st_mode) and b"".join(chunks) == data:
        written(after)


def atomic_write_text(
    path: Path,
    data: str,
    *,
    new_file_mode: int | None = None,
    normalize_line_endings: bool = True,
    temp_prefix: str = STAGING_PREFIX,
    temp_suffix: str = "",
    create_only: bool = False,
    before_publish: Callable[[], bool] | None = None,
    written: Callable[[os.stat_result], None] | None = None,
    file_mode: int | None = None,
    errors: str = "strict",
) -> bool:
    """Atomically write ``data`` (UTF-8) to ``path``; return whether it was published.

    ``errors="surrogateescape"`` writes back bytes a ``surrogateescape`` read kept.

    The temp file is created in ``path.parent`` so the eventual
    ``os.replace`` is a same-filesystem rename. Caller is responsible
    for ensuring the parent directory exists.

    If ``new_file_mode`` is given and ``path`` does not yet exist,
    the temp file's POSIX mode bits are set to that value before
    the rename so the destination is created with the requested
    permissions. Existing files keep their pre-existing mode (we
    do not downgrade nor upgrade perms). The mode hint is silently
    ignored on platforms where ``os.fchmod`` is unavailable
    (e.g. Windows), where POSIX mode bits are not enforced anyway.

    By default CRLF sequences are normalized to LF for deterministic
    generated output. Callers preserving hand-authored byte ranges can
    disable normalization with ``normalize_line_endings=False``.

    ``temp_prefix`` and ``temp_suffix`` let compatibility wrappers retain
    an established sibling-file naming contract without reimplementing the
    atomic write.

    ``create_only`` publishes the completed temp file with an exclusive hard
    link instead of replacement. An existing destination, including one that
    appears during staging, is never overwritten. Unsupported filesystems fail
    explicitly rather than falling back to a racy check followed by replacement.

    ``before_publish`` runs once the temp file is complete, right before it
    is published; when it returns ``False`` the temp file is discarded, the
    destination is left as it is and ``False`` is returned (a compare-and-swap
    against another writer). An exception it raises propagates the same way.

    On any failure, the temp file is removed and the original target
    file (if any) remains untouched.
    """
    path = publish_target(path)
    existed = path.exists()
    existing_mode = stat.S_IMODE(path.stat().st_mode) if existed else None
    _validate_temp_name_fragment(temp_prefix, "temp_prefix")
    _validate_temp_name_fragment(temp_suffix, "temp_suffix")
    fd, tmp_name = tempfile.mkstemp(
        prefix=temp_prefix,
        suffix=temp_suffix,
        dir=str(path.parent),
    )
    fd_wrapped = False
    wrote: os.stat_result | None = None
    try:
        # file_mode is the published file's mode whether or not it existed.
        mode = file_mode if file_mode is not None else (existing_mode if existed else new_file_mode)
        if mode is not None and hasattr(os, "fchmod"):
            with contextlib.suppress(OSError):
                os.fchmod(fd, mode)
        fh = os.fdopen(fd, "w", encoding="utf-8", errors=errors, newline="")
        fd_wrapped = True
        text = normalize_crlf_to_lf(data) if normalize_line_endings else data
        with fh:
            fh.write(text)
            if written is not None:
                fh.flush()
                wrote = os.fstat(fh.fileno())
        if before_publish is not None and not before_publish():
            os.unlink(tmp_name)
            return False
        if create_only:
            os.link(tmp_name, path)
            os.unlink(tmp_name)
        else:
            _replace_atomic_file(tmp_name, path)
        if written is not None:  # only a caller asking for the write token pays for it
            _report_written(path, wrote, text.encode("utf-8"), written)
    except BaseException:  # a cancellation still removes the staged file
        if wrote is not None:  # an interrupt after the rename: still ours
            _report_written(path, wrote, text.encode("utf-8"), written)
        if not fd_wrapped:
            # fdopen never took ownership of the descriptor; close it so
            # Windows can release its lock and the tmp file can be unlinked.
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    forget_manifest_parse(path)
    return True
