"""The checkout holding a project, read from ``.git`` without running Git.

One owner for finding a working tree's own Git directory: the personal skill
record (:mod:`apm_cli.personal.store`) and the released-source record
(:mod:`apm_cli.core.released_sources`) both live there, so each checkout has its
own, Git never stages it and it moves with the checkout.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class CheckoutError(Exception):
    """A ``.git`` that is not followed: a link, unreadable, or not this checkout's."""


@dataclass(frozen=True)
class GitCheckout:
    """One working tree: the project, its own Git directory and the folder holding ``.git``."""

    project: Path
    git_dir: Path
    worktree: Path


def norm_path(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _linked_marker(path: Path) -> bool:
    """Whether *path* exists as a link (any name-surrogate reparse point included)."""
    from apm_cli.utils.path_security import is_link_stat

    try:
        return is_link_stat(os.lstat(path))
    except FileNotFoundError:
        return False


def read_small(path: Path, limit: int = 1 << 16) -> str:
    """Text of a regular file, never blocking on a FIFO or following a link."""
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read(limit).decode("utf-8", errors="replace")


def _linked_worktree(candidate: Path, marker: Path) -> Path:
    """The Git directory a ``.git`` file names, proven to point back at *marker*."""
    try:
        text = read_small(marker)
    except OSError as exc:
        raise CheckoutError(f"The checkout marker {marker} cannot be read ({exc}).") from exc
    line = next((ln for ln in text.splitlines() if ln.startswith("gitdir:")), "")
    target = Path(line[len("gitdir:") :].strip()) if line else None
    if target is None or not str(target):
        raise CheckoutError(f"The checkout marker {marker} names no Git directory.")
    if not target.is_absolute():
        target = candidate / target
    if _linked_marker(target) or not target.is_dir():
        raise CheckoutError(f"The Git directory {target} of this checkout is a link or missing.")
    try:
        back = Path(read_small(target / "gitdir").strip())
    except OSError:
        back = None
    if back is None or norm_path(back) != norm_path(marker):
        raise CheckoutError(f"The Git directory {target} does not belong to this checkout.")
    return Path(os.path.realpath(target))


def find_git_checkout(project: Path) -> GitCheckout | None:
    """The checkout holding *project*, read from ``.git`` without running Git.

    A ``.git`` directory is the main worktree's Git directory; a ``.git`` file
    (``gitdir: <path>``) points a linked worktree at its own one, which must
    point back at it. A ``.git`` that is a link is refused before anything is
    resolved, so no checkout can reach another checkout's state.
    """
    project = Path(os.path.realpath(project))
    for candidate in (project, *project.parents):
        marker = candidate / ".git"
        if _linked_marker(marker):
            raise CheckoutError(f"The checkout marker {marker} is a link; it is not followed.")
        if marker.is_dir():
            return GitCheckout(
                project=project, git_dir=Path(os.path.realpath(marker)), worktree=candidate
            )
        if os.path.lexists(marker):
            return GitCheckout(
                project=project, git_dir=_linked_worktree(candidate, marker), worktree=candidate
            )
    return None
