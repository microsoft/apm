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

from __future__ import annotations

import contextlib
import contextvars
import errno
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.utils.path_security import PublishSite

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


def _link_site(path: Path, *, walk: bool = True) -> PublishSite | None:
    """The bound :class:`PublishSite` of a ``-g`` write through the link *path*, else None.

    A user-scope (``-g``) command writes through a link the user owns at or
    below a harness root or the Claude profile config (the roots
    ``user_scope_link_policy`` enters): the staged file replaces the link's
    regular-file target and the link stays. APM's own state is never a root.
    Any other link a ``-g`` write meets is refused and named, never replaced.
    Outside ``-g`` (or for a non-link) there is no site; callers keep their
    refusal. A link above *path* that another user owns is refused the same way.
    """
    from apm_cli.utils.path_security import refuse_foreign_user_link

    if walk:  # the check closest to the write; walk=False only asks where it lands
        refuse_foreign_user_link(path.parent)
    held = _held_site(path)
    if held is not None:
        return held.borrow()
    if not path.is_symlink():
        return None
    from apm_cli.utils.path_security import open_publish_site, user_link_policy_active

    if not user_link_policy_active():
        return None
    return open_publish_site(path)


# The sites a caller holds open for a link, so the journal record, the write and
# its provenance all use the one directory that was verified (absolute link path).
_HELD_SITES: contextvars.ContextVar[tuple[tuple[str, PublishSite], ...]] = contextvars.ContextVar(
    "apm_held_link_sites", default=()
)


def _held_site(path: Path) -> PublishSite | None:
    held = _HELD_SITES.get()
    if not held:
        return None
    text = os.path.abspath(path)
    return next((site for link, site in held if link == text), None)


@contextlib.contextmanager
def holding_link_site(path: Path, *, walk: bool = False) -> Iterator[PublishSite | None]:
    """Hold the bound site of a ``-g`` write through the link *path* for this block.

    ``None`` when *path* is no followed link. Every write, record and read of
    *path* inside the block reuses that site, so they agree on one verified
    directory; a link that cannot be followed is refused here, naming it.
    """
    site = _link_site(path, walk=walk)
    if site is None:
        yield None
        return
    token = _HELD_SITES.set((*_HELD_SITES.get(), (os.path.abspath(path), site)))
    try:
        yield site
    finally:
        _HELD_SITES.reset(token)
        site.close()


# The sites opened by :func:`hold_link_site` for the enclosing
# :func:`link_site_scope` (None: no scope is open).
_SITE_SCOPE: contextvars.ContextVar[list[PublishSite] | None] = contextvars.ContextVar(
    "apm_link_site_scope", default=None
)


@contextlib.contextmanager
def link_site_scope() -> Iterator[None]:
    """A block in which :func:`hold_link_site` keeps each link's site open.

    One merge reads a linked config, decides and writes it back: holding the
    site for the whole block makes the read, the journal record and the write
    agree on one verified file. Every site is closed when the block ends.
    """
    opened: list[PublishSite] = []
    held = _HELD_SITES.set(_HELD_SITES.get())
    scope = _SITE_SCOPE.set(opened)
    try:
        yield
    finally:
        _SITE_SCOPE.reset(scope)
        _HELD_SITES.reset(held)
        for site in opened:
            site.close()


def hold_link_site(path: Path, *, followed: bool = True) -> None:
    """Judge the link *path* and, inside a :func:`link_site_scope`, hold its site.

    *followed* as :func:`open_publish_site`. Raises its refusal (``OSError``)
    when the link cannot be written through. Outside a scope the site is only
    verified; each later read or write binds its own.
    """
    if _held_site(path) is not None:
        return
    from apm_cli.utils.path_security import open_publish_site

    site = open_publish_site(path, followed=followed)
    scope = _SITE_SCOPE.get()
    if scope is None:
        site.close()
        return
    scope.append(site)
    _HELD_SITES.set((*_HELD_SITES.get(), (os.path.abspath(path), site)))


def borrowed_link_site(path: Path, *, followed: bool = True) -> PublishSite:
    """The held site of the link *path*, or a newly bound one; the caller closes it."""
    held = _held_site(path)
    if held is not None:
        return held.borrow()
    from apm_cli.utils.path_security import open_publish_site

    return open_publish_site(path, followed=followed)


def write_in_place(site: PublishSite, data: bytes) -> None:
    """Overwrite the judged file of *site* in place (an in-place write through a link).

    The entry is opened by name in the held directory without following a link
    and must be the judged regular file before it is truncated.
    """
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(site.name, flags, dir_fd=site.dir_fd)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != site.identity:
            raise site.refusal()
        os.ftruncate(fd, 0)
        _stage_bytes(data, fd)
    finally:
        os.close(fd)


def open_at_site(site: PublishSite, mode: str = "w", **kwargs: object) -> IO:
    """``open(link, mode)`` for writing, in the directory *site*'s verdict judged.

    The judged file is opened by name without following a link and must still
    be that regular file before it is truncated; the handle owns its descriptor.
    """
    if not any(flag in mode for flag in "wa") or "+" in mode:
        raise ValueError(f"open_at_site writes only ('w' or 'a'), not {mode!r}")
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    flags |= os.O_APPEND if "a" in mode else 0
    fd = os.open(site.name, flags, dir_fd=site.dir_fd)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != site.identity:
            raise site.refusal()
        if "w" in mode:
            os.ftruncate(fd, 0)
        os.set_blocking(fd, True)
        return os.fdopen(fd, mode, **kwargs)
    except BaseException:
        os.close(fd)
        raise


def read_at_site(site: PublishSite) -> bytes:
    """The bytes of *site*'s judged file, read in the held directory."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(site.name, flags, dir_fd=site.dir_fd)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != site.identity:
            raise site.refusal()
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def publish_target(path: Path, *, walk: bool = True) -> Path:
    """The file an atomic write to *path* replaces (#5578): see :func:`_link_site`.

    Outside ``-g`` the path is returned unchanged. A writer must publish through
    the bound site (``atomic_write_text``, ``atomic_copy``), not this path.
    """
    site = _link_site(path, walk=walk)
    if site is None:
        return path
    with site:
        return site.target


def _open_staging_at(site: PublishSite, prefix: str, suffix: str) -> tuple[int, str]:
    """Create a new staging file in the site's directory; never follows a link."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    for _attempt in range(100):
        name = f"{prefix}{secrets.token_hex(4)}{suffix}"
        try:
            return os.open(name, flags, 0o600, dir_fd=site.dir_fd), name
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no free staging name", str(site.target.parent))


def _publish_at_site(
    site: PublishSite,
    stage: Callable[[int, str], None],
    *,
    prefix: str = STAGING_PREFIX,
    suffix: str = "",
    create_only: bool = False,
    before_publish: Callable[[], bool] | None = None,
) -> bool:
    """Stage through *stage* in the site's directory and publish over its judged entry.

    The entry is re-checked to be the judged file right before the rename (or
    exclusive link); a changed entry is refused naming the link, never replaced.
    """
    fd, tmp_name = _open_staging_at(site, prefix, suffix)
    try:
        try:
            stage(fd, tmp_name)
            staged = os.fstat(fd)
        finally:
            os.close(fd)
        if before_publish is not None and not before_publish():
            os.unlink(tmp_name, dir_fd=site.dir_fd)
            return False
        if not site.holds_judged():
            raise site.refusal()
        if create_only:
            os.link(tmp_name, site.name, src_dir_fd=site.dir_fd, dst_dir_fd=site.dir_fd)
            os.unlink(tmp_name, dir_fd=site.dir_fd)
        else:
            os.replace(tmp_name, site.name, src_dir_fd=site.dir_fd, dst_dir_fd=site.dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name, dir_fd=site.dir_fd)
        raise
    site.rebind((staged.st_dev, staged.st_ino))
    return True


def publish_bytes_at_site(site: PublishSite, data: bytes, mode: int) -> None:
    """Atomically replace *site*'s judged file with *data*, given *mode*."""

    def stage(fd: int, _tmp_name: str) -> None:
        _stage_bytes(data, fd)
        os.fchmod(fd, mode)

    _publish_at_site(site, stage)


def _held_mode(site: PublishSite) -> int:
    return stat.S_IMODE(os.stat(site.name, dir_fd=site.dir_fd, follow_symlinks=False).st_mode)


def _copy_at_site(site: PublishSite, source: Path, *, metadata: bool, data: bytes | None) -> None:
    """:func:`atomic_copy` over the judged file of a followed link, through its site."""
    source_stat = os.stat(source)
    mode = stat.S_IMODE(source_stat.st_mode) if metadata else _held_mode(site)

    def stage(fd: int, tmp_name: str) -> None:
        if data is None:
            _stage_copy(source, fd)
        else:
            _stage_bytes(data, fd)
        _stage_metadata(fd, tmp_name, mode, source_stat if metadata else None)

    _publish_at_site(site, stage)


def _write_text_at_site(
    site: PublishSite,
    encoded: bytes,
    *,
    mode: int | None,
    written: Callable[[os.stat_result], None] | None,
    **publish: object,
) -> bool:
    """:func:`atomic_write_text` over the judged file of a followed link, through its site."""
    wrote: list[os.stat_result] = []

    def stage(fd: int, _tmp_name: str) -> None:
        if mode is not None:
            with contextlib.suppress(OSError):
                os.fchmod(fd, mode)
        _stage_bytes(encoded, fd)
        if written is not None:
            wrote.append(os.fstat(fd))

    try:
        published = _publish_at_site(site, stage, **publish)
    finally:
        if wrote:
            _report_written(Path(site.name), wrote[0], encoded, written, dir_fd=site.dir_fd)
    return published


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
    site = _link_site(destination)
    if site is not None:
        with site:
            _copy_at_site(site, source, metadata=metadata, data=data)
        return destination
    target = destination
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


# A staging file untouched this long belongs to no write still in flight: an atomic
# write stages and renames a manifest-sized file in well under a second.
STAGING_ABANDONED_AFTER = 10.0


def discard_staging_leftovers(folder: Path, *, unless: Path | None = None) -> list[str]:
    """Remove the staging files an interrupted atomic write left in *folder* (#7223).

    Only the exact shape an atomic write creates goes: a staging name
    (:data:`STAGING_NAME`), a regular file (no link or reparse point) with one
    link, owner-only permissions on POSIX (``mkstemp`` creates it 0600), and
    unchanged for :data:`STAGING_ABANDONED_AFTER` seconds. Some writers (``apm
    compile``) hold no lifecycle lock, so a younger file may still be renamed by
    its write; its age counts the newest of its data and metadata changes
    (``stat_token.written_at``). *unless* (APM home) is never listed, and nothing
    is removed on a filesystem another host's clock stamps.
    """
    removed: list[str] = []
    if unless is not None and os.path.abspath(folder) == os.path.abspath(unless):
        return removed  # APM home: a recorded -g no-op must never list it (read set)
    try:
        names = [name for name in os.listdir(folder) if STAGING_NAME.fullmatch(name)]
    except OSError:
        return removed
    if not names or not _local_clock(folder):
        return removed
    from apm_cli.utils.stat_token import stamp_of, written_at

    oldest = time.time_ns() - int(STAGING_ABANDONED_AFTER * 1_000_000_000)
    for name in names:
        path = os.path.join(folder, name)
        with contextlib.suppress(OSError):
            info = os.lstat(path)
            if _staging_shaped(info) and written_at(stamp_of(info)) <= oldest:
                os.unlink(path)
                removed.append(name)
    return removed


def _staging_shaped(info: os.stat_result) -> bool:
    """A regular file with one link, as an atomic write creates it: owner-only on
    POSIX; on Windows (no POSIX permission bits) never a reparse point."""
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return False
    if os.name == "nt":
        attributes = getattr(info, "st_file_attributes", 0)
        return not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return not info.st_mode & 0o077


def _local_clock(folder: Path) -> bool:
    """Whether this host's clock stamps *folder*'s filesystem: a local drive on Windows."""
    if os.name != "nt":
        from apm_cli.utils.stat_token import clock_is_host

        return clock_is_host(folder)
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(folder))[0] + "\\"
        # DRIVE_FIXED (3) or DRIVE_RAMDISK (6); network, removable and UNC are not.
        return ctypes.windll.kernel32.GetDriveTypeW(root) in (3, 6)
    except (AttributeError, OSError, ValueError):
        return False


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
    *,
    dir_fd: int | None = None,
) -> None:
    """Report the published file to *written* while *path* still holds what was written.

    *dir_fd*: *path* is a name in that open directory (a followed link's site).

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
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0), dir_fd=dir_fd)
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
    _validate_temp_name_fragment(temp_prefix, "temp_prefix")
    _validate_temp_name_fragment(temp_suffix, "temp_suffix")
    site = _link_site(path)
    if site is not None:
        text = normalize_crlf_to_lf(data) if normalize_line_endings else data
        with site:
            return _write_text_at_site(
                site,
                text.encode("utf-8", errors),
                mode=file_mode if file_mode is not None else _held_mode(site),
                written=written,
                prefix=temp_prefix,
                suffix=temp_suffix,
                create_only=create_only,
                before_publish=before_publish,
            )
    existed = path.exists()
    existing_mode = stat.S_IMODE(path.stat().st_mode) if existed else None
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
    return True
