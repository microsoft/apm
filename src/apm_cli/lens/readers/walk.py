"""A lean, bounded, read-only walker and file reader for harness locations.

Never raises for anything found on disk: every outcome is a status word
(``read``, ``absent``, ``unreadable``, ``truncated``) plus a short reason.

* One ``os.scandir`` per visited directory, ``d_type`` only; links (and
  Windows junctions) below a root are reported, never followed or descended.
* A root that is itself a link is followed only when the current user owns it
  (dotfile managers); otherwise ``unreadable: link not followed``.
* Walks stop at ``MAX_ENTRIES`` per root and report ``truncated``.
* Files open non-blocking and only as regular files (a FIFO or device never
  hangs the run), with a byte cap; frontmatter reads at most 64 KiB.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from apm_cli.utils.path_security import is_link_stat, open_regular_file, user_owned_link

MAX_ENTRIES = 2000
FRONTMATTER_FIRST_READ = 8 * 1024
FRONTMATTER_CAP = 64 * 1024

WalkStatus = Literal["read", "absent", "unreadable", "truncated"]


@dataclass(frozen=True)
class WalkEntry:
    """One directory entry under a root (``rel`` is POSIX, relative to the root)."""

    rel: str
    name: str
    is_dir: bool
    is_file: bool
    is_link: bool


@dataclass(frozen=True)
class WalkResult:
    status: WalkStatus
    reason: str = ""
    entries: tuple[WalkEntry, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class FileResult:
    status: WalkStatus
    reason: str = ""
    data: bytes | None = None
    is_link: bool = False


def _os_reason(exc: OSError) -> str:
    if exc.errno in (errno.EACCES, errno.EPERM):
        return "permission denied"
    if exc.errno == errno.ELOOP:
        return "link not followed"
    return (exc.strerror or type(exc).__name__).lower()


def _owned(path: str) -> bool:
    """Whether the current user owns the link *path* (judged by path_security)."""
    try:
        return bool(user_owned_link(Path(path)))
    except Exception:
        return False


def _absent(exc: OSError) -> bool:
    return isinstance(exc, (FileNotFoundError, NotADirectoryError))


def probe(path: str) -> os.stat_result | None:
    """``lstat`` *path*; ``None`` when it does not exist or cannot be judged."""
    try:
        return os.lstat(path)
    except OSError:
        return None


def root_stat(path: str) -> os.stat_result | None:
    """``lstat`` a root, following it only when it is a link the current user owns."""
    st = probe(path)
    if st is None or not stat.S_ISLNK(st.st_mode):
        return st
    if not _owned(path):
        return None
    try:
        return os.stat(path)
    except OSError:
        return None


def root_status(path: str, *, follow_user_link: bool) -> tuple[WalkStatus | None, str]:
    """Judge a walk root: ``(None, "")`` when it is a directory to scan."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        return ("absent", "") if _absent(exc) else ("unreadable", _os_reason(exc))
    if stat.S_ISLNK(st.st_mode):
        if not (follow_user_link and _owned(path)):
            return "unreadable", "link not followed"
        try:
            st = os.stat(path)
        except OSError as exc:
            return ("absent", "") if _absent(exc) else ("unreadable", _os_reason(exc))
    if not stat.S_ISDIR(st.st_mode):
        return "unreadable", "not a directory"
    return None, ""


_NOFOLLOW_DIR = getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FD_LISTING = os.name == "posix" and os.scandir in os.supports_fd and bool(_NOFOLLOW_DIR)


def _list_dir(
    directory: str, *, below_root: bool, allowance: int = MAX_ENTRIES
) -> list[tuple[str, bool, bool, bool]]:
    """``(name, is_link, is_dir, is_file)`` per entry, sorted by name.

    At most *allowance* + 1 entries are drained, so a huge directory costs only
    the walk's remaining budget (the extra entry proves the cap was reached).

    Below the root, the directory is opened with ``O_NOFOLLOW`` and listed by
    descriptor (POSIX), so a folder swapped for a link after it was listed is
    refused instead of followed.
    """
    if below_root and _FD_LISTING:
        descriptor = os.open(directory, os.O_RDONLY | _NOFOLLOW_DIR)
        try:
            with os.scandir(descriptor) as iterator:
                return _entries(iterator, allowance)
        finally:
            os.close(descriptor)
    with os.scandir(directory) as iterator:
        return _entries(iterator, allowance)


# Windows junctions are directories to ``DirEntry.is_symlink``; there the
# entry's own (free) stat is judged by the canonical link predicate.
_JUNCTIONS = os.name == "nt"


def _entries(iterator, allowance: int) -> list[tuple[str, bool, bool, bool]]:
    """At most *allowance* + 1 entries, sorted by name; the rest are never read."""
    rows = []
    for child in iterator:
        try:
            is_link = child.is_symlink() or (
                _JUNCTIONS and is_link_stat(child.stat(follow_symlinks=False))
            )
            is_dir = not is_link and child.is_dir(follow_symlinks=False)
            is_file = not is_link and child.is_file(follow_symlinks=False)
        except OSError:
            is_link, is_dir, is_file = False, False, False
        rows.append((child.name, is_link, is_dir, is_file))
        if len(rows) > allowance:
            break
    return sorted(rows)


def walk(
    root: str,
    depth: int,
    *,
    follow_user_link: bool = False,
    leaf: Callable[[str], bool] | None = None,
    max_entries: int = MAX_ENTRIES,
) -> WalkResult:
    """List *root* down to *depth* levels (1 = direct children only).

    A directory for which *leaf* returns true is listed but not descended.
    Never follows a link below the root and never raises.
    """
    status, reason = root_status(root, follow_user_link=follow_user_link)
    if status is not None:
        return WalkResult(status, reason)
    entries: list[WalkEntry] = []
    pending: list[tuple[str, str, int]] = [(root, "", 1)]
    partial = ""
    while pending:
        directory, prefix, level = pending.pop()
        try:
            children = _list_dir(
                directory, below_root=directory != root, allowance=max_entries - len(entries)
            )
        except OSError as exc:
            if directory == root:
                return WalkResult("unreadable", _os_reason(exc))
            partial = partial or f"{prefix}: {_os_reason(exc)}"
            continue
        for name, is_link, is_dir, is_file in children:
            if len(entries) >= max_entries:
                return WalkResult("truncated", f"stopped at {max_entries} entries", tuple(entries))
            rel = f"{prefix}/{name}" if prefix else name
            entries.append(WalkEntry(rel, name, is_dir, is_file, is_link))
            path = os.path.join(directory, name)
            if is_dir and level < depth and not (leaf is not None and leaf(path)):
                pending.append((path, rel, level + 1))
    if partial:
        return WalkResult("unreadable", f"partial: {partial}", tuple(entries))
    return WalkResult("read", "", tuple(entries))


def _open_regular(path: str, *, follow_links: bool):
    return open_regular_file(Path(path), follow_links=follow_links)


def read_file(
    path: str,
    max_bytes: int,
    *,
    follow_user_link: bool = False,
    root_owned: bool = False,
) -> FileResult:
    """Read a whole small regular file, or report why not. Never blocks or raises."""
    judged = _judge_file(path, follow_user_link=follow_user_link, root_owned=root_owned)
    if isinstance(judged, FileResult):
        return judged
    return _read_regular(path, max_bytes, is_link=judged, root_owned=root_owned)


def _judge_file(path: str, *, follow_user_link: bool, root_owned: bool) -> FileResult | bool:
    """A ``FileResult`` when *path* must not be read, else whether it is a link to follow."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        return FileResult("absent") if _absent(exc) else FileResult("unreadable", _os_reason(exc))
    is_link = stat.S_ISLNK(st.st_mode)
    if is_link and not (follow_user_link and not root_owned and _owned(path)):
        return FileResult("unreadable", "link not followed", is_link=True)
    if root_owned and _not_root_owned(st):
        return FileResult("unreadable", _NOT_ROOT_OWNED)
    return is_link


_NOT_ROOT_OWNED = "not root-owned or world-writable"


def _not_root_owned(st: os.stat_result) -> bool:
    """POSIX only: on Windows the gate relies on the %ProgramFiles% ACLs (no uid)."""
    return os.name == "posix" and (st.st_uid != 0 or bool(st.st_mode & stat.S_IWOTH))


def _read_regular(
    path: str, max_bytes: int, *, is_link: bool, root_owned: bool = False
) -> FileResult:
    too_large = FileResult("unreadable", f"larger than {max_bytes} bytes", is_link=is_link)
    try:
        with _open_regular(path, follow_links=is_link) as handle:
            opened = os.fstat(handle.fileno())
            # Re-judged on the opened file: a swap after the lstat cannot pass the gate.
            if root_owned and _not_root_owned(opened):
                return FileResult("unreadable", _NOT_ROOT_OWNED, is_link=is_link)
            if opened.st_size > max_bytes:
                return too_large
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        reason = (
            "not a regular file" if type(exc).__name__ == "NotRegularFileError" else _os_reason(exc)
        )
        return FileResult("unreadable", reason, is_link=is_link)
    except Exception as exc:
        return FileResult("unreadable", type(exc).__name__, is_link=is_link)
    if len(data) > max_bytes:
        return too_large
    return FileResult("read", "", data, is_link=is_link)


def read_frontmatter_block(path: str) -> str | None:
    """The YAML text between the leading ``---`` fences, or ``None``.

    One 8 KiB read; extended to a hard 64 KiB cap only while the fence is
    unclosed. Never follows a link, never blocks on a FIFO, never raises.
    """
    try:
        with _open_regular(path, follow_links=False) as handle:
            data = handle.read(FRONTMATTER_FIRST_READ)
            if not data.startswith(b"---"):
                return None
            end = _fence_end(data)
            if end < 0 and len(data) == FRONTMATTER_FIRST_READ:
                data += handle.read(FRONTMATTER_CAP - FRONTMATTER_FIRST_READ)
                end = _fence_end(data)
    except Exception:
        return None
    if end < 0:
        return None
    first_newline = data.find(b"\n")
    try:
        return data[first_newline + 1 : end].decode("utf-8")
    except UnicodeDecodeError:
        return None


def _fence_end(data: bytes) -> int:
    """Offset of the closing ``---`` line after the opening fence, or -1."""
    first_newline = data.find(b"\n")
    if first_newline < 0:
        return -1
    position = first_newline
    while True:
        found = data.find(b"\n---", position)
        if found < 0:
            return -1
        tail = data[found + 4 : found + 6]
        if tail[:1] in (b"\n", b"\r", b"") or tail.strip() == b"":
            return found + 1
        position = found + 4
