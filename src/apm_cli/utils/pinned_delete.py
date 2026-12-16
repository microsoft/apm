"""Delete a file only inside the project folder a check saw (#6608 C3e, C3f).

A containment check followed by a delete by path races a folder swapped for a
link in between: the delete follows the link out of the project. On POSIX the
file's folder is opened from the project root one component at a time, never
following a link (an openat chain), and the file is hashed and deleted through
that held folder, so no later swap of any folder on the way can redirect it.
Windows re-reads the folder's final path just before the delete; the window
left between the two is a named residual.

Cost (POSIX): one open and one close per path component, one open, fstat and
hashed read of the file, and one unlinkat, per retired file.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_DELETED, _MISSING, _EDITED, _MOVED = "deleted", "missing", "edited", "moved"


def folder_identity(folder: Path) -> object | None:
    """The final path of *folder* on Windows, ``None`` when it is not a plain directory."""
    from apm_cli.utils.realpath_win import final_directory_path

    return final_directory_path(str(folder))


def retire_file(project_root: Path, relative: str, expected: str) -> str:
    """Delete *relative* when it still holds the *expected* sha256.

    Returns ``"deleted"``, ``"missing"`` (no such regular file), ``"edited"``
    (other bytes; kept) or ``"moved"`` (a folder on the way is a link or changed
    while it was checked; kept).
    """
    if os.name == "nt":
        return _retire_windows(project_root / relative, expected)
    parent = _held_parent(project_root, relative)
    if isinstance(parent, str):
        return parent
    name = Path(relative).name
    try:
        current = _held_digest(parent, name)
        if current is None:
            return _MISSING
        if current != expected:
            return _EDITED
        os.unlink(name, dir_fd=parent)
        return _DELETED
    finally:
        os.close(parent)


def _held_parent(project_root: Path, relative: str) -> int | str:
    """A descriptor of *relative*'s folder, opened from *project_root* down without
    following a link; ``"missing"`` or ``"moved"`` when it cannot be held."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        descriptor = os.open(project_root, os.O_RDONLY | os.O_DIRECTORY)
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


def _held_digest(parent: int, name: str) -> str | None:
    """sha256 of the regular file *name* in the held folder, read without following a link."""
    try:
        # Non-blocking: a FIFO here opens at once and fails the regular-file check (L1).
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(name, flags, dir_fd=parent)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1 << 20):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _retire_windows(path: Path, expected: str) -> str:
    pinned = folder_identity(path.parent)
    if pinned is None:
        return _MOVED
    if path.is_symlink() or not path.is_file():
        return _MISSING
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        return _EDITED
    if folder_identity(path.parent) != pinned:
        return _MOVED
    path.unlink()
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
