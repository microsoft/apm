"""Python bytecode caches in APM-owned skill folders: the one owner that removes them.

A skill script that runs leaves ``__pycache__/*.pyc`` next to it. Install and
update prune those caches from the skill folders APM deploys, and uninstall
removes them with the folder; both go through :func:`prune_python_bytecode_caches`.
Only files that :func:`apm_cli.security.gate.is_python_bytecode_cache_path`
matches are deleted. A symlink is never followed or removed, and any other
file keeps its ``__pycache__`` directory in place.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

from apm_cli.integration import write_seam
from apm_cli.security.gate import is_python_bytecode_cache_path

_CACHE_DIR = "__pycache__"


def prune_python_bytecode_caches(root: Path) -> bool:
    """Remove the ``__pycache__`` bytecode under *root*; True when every cache went.

    Directories are listed once each to find caches; only a cache directory is
    walked, so a skill without one costs one listing per directory level.
    """
    if root.is_symlink() or not root.is_dir():
        return True
    pruned = True
    for current, directories, _files in os.walk(root):
        base = Path(current)
        if _CACHE_DIR in directories:
            pruned = _remove_cache(base / _CACHE_DIR, root) and pruned
        directories[:] = [name for name in directories if name != _CACHE_DIR]
    return pruned


def _remove_cache(cache: Path, root: Path) -> bool:
    if cache.is_symlink():
        return False
    for current, directories, files in os.walk(cache, topdown=False):
        base = Path(current)
        for name in files:
            path = base / name
            if path.is_symlink() or not is_python_bytecode_cache_path(path.relative_to(root)):
                return False
            write_seam.unlink(path)
        for name in directories:
            if not remove_empty_directory(base / name):
                return False
    return remove_empty_directory(cache)


def remove_empty_directory(path: Path) -> bool:
    """rmdir *path*; False when it is a symlink or no longer empty."""
    if path.is_symlink():
        return False
    try:
        write_seam.rmdir(path)
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
            return False
        raise
    return True
