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
import stat
from pathlib import Path

from apm_cli.integration import write_seam
from apm_cli.security.gate import is_python_bytecode_cache_path
from apm_cli.utils.diagnostics import printable_ascii_text

_CACHE_DIR = "__pycache__"


def prune_python_bytecode_caches(root: Path, caches: list[Path] | None = None) -> bool:
    """Remove the ``__pycache__`` bytecode under *root*; True when every cache went.

    Directories are listed once each to find caches; only a cache directory is
    walked, so a skill without one costs one listing per directory level. With
    *caches* (the outermost ``__pycache__`` folders a walk of *root* already
    found), nothing is listed again (#5838).
    """
    try:  # one lstat: a link or a missing folder has no caches to prune
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            return True
    except FileNotFoundError:
        return True
    pruned = True
    if caches is not None:
        from apm_cli.integration.skill_layout import linked_below

        for cache in caches:
            if linked_below(root, cache):  # a folder swapped to a link since the walk
                continue
            pruned = _remove_cache(cache, root) and pruned
        return pruned
    for current, directories, _files in os.walk(root):
        base = Path(current)
        if _CACHE_DIR in directories:
            pruned = _remove_cache(base / _CACHE_DIR, root) and pruned
        directories[:] = [name for name in directories if name != _CACHE_DIR]
    return pruned


def prune_deployed_skill_caches(
    destination: Path,
    label: str,
    diagnostics=None,
    package: str = "",
    caches: list[Path] | None = None,
) -> None:
    """Install and update: prune *destination*'s caches without ever failing the command.

    A cache that cannot be removed is kept and named once as a warning; a
    cache kept because it holds a link or another file is named in verbose
    output only.
    """
    from apm_cli.core.command_logger import library_logger
    from apm_cli.core.remediation import kept_note

    subject = f"the bytecode cache in {printable_ascii_text(label)}"
    try:
        if prune_python_bytecode_caches(destination, caches):
            return
    except OSError as exc:
        message = kept_note(
            subject, f"it could not be removed ({exc.strerror or type(exc).__name__})"
        )
        if diagnostics is not None:
            diagnostics.warn(message, package=package)
        else:
            library_logger().warning(message)
        return
    if getattr(diagnostics, "verbose", False):
        from apm_cli.utils.console import _rich_info

        _rich_info(kept_note(subject, "it holds a link or a file that is not bytecode"))


def _remove_cache(cache: Path, root: Path) -> bool:
    """Remove *cache* whole, or nothing when it holds a link or a file that is not bytecode."""
    if cache.is_symlink():
        return False
    walk = list(os.walk(cache, topdown=False))
    for current, directories, files in walk:
        base = Path(current)
        if any((base / name).is_symlink() for name in directories) or any(
            (base / name).is_symlink()
            or not is_python_bytecode_cache_path((base / name).relative_to(root))
            for name in files
        ):
            return False
    for current, directories, files in walk:
        base = Path(current)
        for name in files:
            write_seam.unlink(base / name)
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
