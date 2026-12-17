"""Delete a file only inside the project folder a check saw (#6608 C3e, C3f).

A containment check followed by a delete by path races a folder swapped for a
link in between: the delete follows the link out of the project. On POSIX the
file's folder is opened from the project root one component at a time, never
following a link (an openat chain), and the file is hashed and deleted through
that held folder, so no later swap of any folder on the way can redirect it.
Windows re-reads the folder's final path just before the delete; the window
left between the two is a named residual.

The file is opened non-blocking and read only when it is a regular file (#6397),
and just before the delete the name must still be that file with the stat token
the hash saw: a file swapped in after the hash is kept as moved, the same inode
rewritten in place (size, mtime or ctime changed) is kept as edited. A delete the
OS refuses (a folder APM may not write, a file another process holds on Windows) is
kept as denied, so a retirement never stops partway (FU-6865a).

Cost (POSIX): one open and one close per path component, one open, fstat and
hashed read of the file, one fstatat and one unlinkat, per retired file. The
read streams: memory stays bounded by one 1 MiB chunk, whatever the file size. A
refused unlink costs nothing more.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from apm_cli.utils.content_hash import canonical_digest_of_chunks
from apm_cli.utils.stat_token import stamp_of

_DELETED, _MISSING, _EDITED, _MOVED, _DENIED = "deleted", "missing", "edited", "moved", "denied"
_CHUNK = 1 << 20  # the digest streams: memory stays bounded by one chunk, not the file


def folder_identity(folder: Path) -> object | None:
    """The final path of *folder* on Windows (its ``(dev, ino)`` elsewhere, so the branch
    that uses it runs on any OS), ``None`` when it is not a plain directory."""
    if os.name != "nt":
        try:
            info = os.lstat(folder)
        except OSError:
            return None
        return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None
    from apm_cli.utils.realpath_win import final_directory_path

    return final_directory_path(str(folder))


def retire_file(project_root: Path, relative: str, expected: str) -> str:
    """Delete *relative* when it still holds the *expected* digest (the receipt's
    ``content_hash.canonical_digest``: CRLF read as LF for text).

    Returns ``"deleted"``, ``"missing"`` (nothing at the name), ``"edited"``
    (other bytes, not a regular file, or unreadable; kept), ``"moved"`` (a folder on the way
    is a link, or the name changed while it was checked; kept) or ``"denied"`` (the OS
    refused the delete; kept).
    """
    if os.name == "nt":
        return _retire_windows(project_root / relative, expected)
    parent = _held_parent(project_root, relative)
    if isinstance(parent, str):
        return parent
    name = Path(relative).name
    try:
        held = _held_file(parent, name)
        if isinstance(held, str):
            return held
        current, token = held
        if current != expected:
            return _EDITED
        try:
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return _MISSING
        if (named.st_dev, named.st_ino) != token[:2]:
            return _MOVED  # another file took the name after the hash
        if stamp_of(named) != token:
            return _EDITED  # the hashed file was rewritten in place after the hash
        return _unlinked(lambda: os.unlink(name, dir_fd=parent))
    finally:
        os.close(parent)


def _held_parent(project_root: Path, relative: str) -> int | str:
    """A descriptor of *relative*'s folder, opened from *project_root* down without
    following a link; ``"missing"`` or ``"moved"`` when it cannot be held."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        descriptor = os.open(project_root, flags)  # the root itself is never followed
    except OSError:
        return _MOVED
    for part in Path(relative).parts[:-1]:
        try:
            child = os.open(part, flags, dir_fd=descriptor)
        except FileNotFoundError:
            os.close(descriptor)
            return _MISSING
        except OSError:  # a link (ELOOP), a file (ENOTDIR) or unreadable: never followed
            os.close(descriptor)
            return _MOVED
        os.close(descriptor)
        descriptor = child
    return descriptor


def _held_file(parent: int, name: str) -> tuple[str, tuple[int, ...]] | str:
    """``(canonical digest, stat token)`` of the regular file *name* in the held folder, opened
    non-blocking without following a link; ``"missing"``, or ``"edited"`` for anything a
    retirement must not read or delete (a FIFO, socket, device or link)."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _EDITED
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            return _EDITED
        chunks = iter(lambda: os.read(descriptor, _CHUNK), b"")
        return canonical_digest_of_chunks(chunks), stamp_of(info)
    finally:
        os.close(descriptor)


def _retire_windows(path: Path, expected: str) -> str:
    pinned = folder_identity(path.parent)
    if pinned is None:
        return _MOVED
    held = _read_named(path)
    if isinstance(held, str):
        return held
    digest, token = held
    if digest != expected:
        return _EDITED
    if folder_identity(path.parent) != pinned:
        return _MOVED
    if (changed := _changed_since(path, token)) is not None:
        return changed
    return _unlinked(path.unlink)


def _read_named(path: Path) -> tuple[str, tuple[int, ...]] | str:
    """``(canonical digest, stat token)`` of the regular file at *path*, as ``_held_file``
    reads it on POSIX; ``"missing"`` only for ENOENT, ``"edited"`` for another entry at
    the name (a folder or link, #6836 FYurY) or one whose metadata or bytes cannot be
    read, kept and named (FSN04)."""
    try:
        named = os.lstat(path)
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _EDITED
    if not stat.S_ISREG(named.st_mode):
        return _EDITED
    try:
        with open(path, "rb") as handle:  # the token is the handle's: the bytes it read
            token = stamp_of(os.fstat(handle.fileno()))
            return canonical_digest_of_chunks(iter(lambda: handle.read(_CHUNK), b"")), token
    except OSError:
        return _EDITED


def _changed_since(path: Path, token: tuple[int, ...]) -> str | None:
    """Whether the name still holds the hashed file, unchanged, as on POSIX (FWc6S):
    ``"missing"``, ``"moved"`` (another file took the name) or ``"edited"`` (rewritten
    in place after the hash), else ``None``.

    The name is re-opened and that handle's stat compared with the handle stat the
    token came from, like with like: on NTFS a path stat can come from a lazily
    updated directory entry and read an unchanged file as edited (#6868). Only
    (dev, ino, size, mtime) compare; a link at the name is never followed.
    cost: one extra open, on Windows only.
    """
    if path.is_symlink():
        return _MOVED
    try:
        with open(path, "rb") as handle:
            named = os.fstat(handle.fileno())
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _EDITED
    if (named.st_dev, named.st_ino) != token[:2]:
        return _MOVED
    if stamp_of(named)[:4] != token[:4]:
        return _EDITED
    return None


def _unlinked(unlink) -> str:
    """Run *unlink*: ``"deleted"``, ``"missing"`` (ENOENT), or ``"denied"`` for any other
    OSError (EACCES, EPERM, EROFS, EBUSY): the file is kept and named, never an abort."""
    try:
        unlink()
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _DENIED
    return _DELETED


def prune_empty_parents(project_root: Path, folder: Path) -> None:
    """Remove *folder* and each emptied folder above it, stopping at *project_root*."""
    root = project_root.resolve()
    current = folder
    while current.resolve() != root and root in current.resolve().parents:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent
