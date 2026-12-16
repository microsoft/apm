"""Delete a file only inside the folder a check saw (#6608 C3e).

A containment check followed by a delete by path races a folder swapped for a
link in between: the delete follows the link out of the project. The folder's
identity is recorded when it is checked, and the delete runs only against that
same folder. Cost: one open plus one fstat per deleted file (POSIX).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path


def folder_identity(folder: Path) -> object | None:
    """What :func:`unlink_in` pins to: ``(st_dev, st_ino)`` on POSIX, the final path on
    Windows; ``None`` when *folder* is not a plain directory."""
    if os.name == "nt":
        from apm_cli.utils.realpath_win import final_directory_path

        return final_directory_path(str(folder))
    try:
        info = os.lstat(folder)
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def unlink_in(path: Path, pinned: object | None) -> bool:
    """Delete *path* when its folder is still the one *pinned* names; ``False`` keeps it.

    POSIX opens the folder without following a link, compares its identity and
    deletes through that descriptor. Windows re-reads the folder's final path just
    before the delete; the window left between the two is a named residual.
    """
    if pinned is None:
        return False
    if os.name == "nt":
        if folder_identity(path.parent) != pinned:
            return False
        path.unlink()
        return True
    try:
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != pinned:
            return False
        os.unlink(path.name, dir_fd=descriptor)
    finally:
        os.close(descriptor)
    return True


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
