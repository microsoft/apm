"""The project paths git ignores and does not track, for compile placement (#7446).

A generated folder such as ``public/`` exists in one checkout and not in another
(CI), so counting its files made ``apm compile`` place instructions differently
in each, and ``apm audit --ci`` (``agents-md-current``) judged a committed
AGENTS.md stale. Placement and coverage read these paths through
:meth:`CompileInventory.git_ignored`, so ``apm compile`` and the audit's dry-run
compile agree in every checkout.

A path is left out only on positive evidence: git itself names it (or a folder
holding it) as ignored and untracked. A tracked file always counts, even when an
ignore rule matches it. Anything git does not name counts, as it did before, so a
path spelled differently from git's listing is never dropped by inference. Outside
git (or when git cannot answer) nothing is ignored, so a project that is not a git
repository compiles as before.

cost: one batched ``git ls-files`` per compile
(:func:`apm_cli.install.checkout_listing.ignored_listing`); a path whose name is
not in Unicode NFC costs two ``lstat`` calls to prove it is the entry git lists
precomposed (macOS).
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def _parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts


@dataclass(frozen=True)
class GitIgnored:
    """What git reports as ignored under the compile root (POSIX parts)."""

    ignored_files: frozenset[tuple[str, ...]] = frozenset()
    ignored_dirs: frozenset[tuple[str, ...]] = frozenset()
    tracked: frozenset[tuple[str, ...]] = frozenset()
    root: Path | None = None

    def __bool__(self) -> bool:
        return bool(self.ignored_files or self.ignored_dirs)

    def _under_ignored_dir(self, parts: tuple[str, ...], depth: int) -> bool:
        return any(parts[:index] in self.ignored_dirs for index in range(1, depth + 1))

    def _names_file(self, parts: tuple[str, ...]) -> bool:
        if parts in self.tracked:
            return False  # tracked wins, even when an ignore rule matches it
        return parts in self.ignored_files or self._under_ignored_dir(parts, len(parts) - 1)

    def _composed(self, parts: tuple[str, ...]) -> tuple[str, ...] | None:
        """*parts* precomposed (NFC) as git on macOS lists it, or ``None`` when the
        name is already NFC."""
        if all(unicodedata.is_normalized("NFC", part) for part in parts):
            return None
        return tuple(unicodedata.normalize("NFC", part) for part in parts)

    def _same_entry(self, parts: tuple[str, ...], composed: tuple[str, ...]) -> bool:
        """Whether the decomposed name on disk is the very entry git lists precomposed
        (same ``(st_dev, st_ino)``), so a real NFC twin (Linux) is never taken for it.
        Asked only when the precomposed name hits a listed ignored entry."""
        if self.root is None:
            return False
        here = _identity(self.root.joinpath(*parts))
        return here is not None and here == _identity(self.root.joinpath(*composed))

    def covers_directory(self, parts: tuple[str, ...]) -> bool:
        """Whether git names the directory at *parts* (or one holding it) as ignored
        and untracked; git never reports a folder that holds a tracked file that way."""
        if not self or not parts:
            return False
        if self._under_ignored_dir(parts, len(parts)):
            return True
        composed = self._composed(parts)
        return (
            composed is not None
            and self._under_ignored_dir(composed, len(composed))
            and self._same_entry(parts, composed)
        )

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether git names the file at *parts* (or a folder holding it) as ignored and
        untracked. A tracked file is never covered."""
        if not self or not parts:
            return False
        if self._names_file(parts):
            return True
        composed = self._composed(parts)
        return (
            composed is not None
            and self._names_file(composed)
            and self._same_entry(parts, composed)
        )


NOTHING_IGNORED = GitIgnored()


def _identity(path: Path) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of *path*; ``None`` when it is missing or the volume
    reports an inode of 0, which proves nothing."""
    try:
        stat = os.lstat(path)
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino) if stat.st_ino else None


def git_ignored(root: Path) -> GitIgnored:
    """The ignored, untracked paths under *root*, as git names them.

    :data:`NOTHING_IGNORED` outside a git work tree, when git cannot answer, or when
    the project folder itself is ignored (a project inside an ignored folder keeps
    every file).
    """
    from apm_cli.install.checkout_listing import ListingUnknownError, ignored_listing

    try:
        listing = ignored_listing(root)
    except ListingUnknownError:
        return NOTHING_IGNORED
    if listing is None:
        return NOTHING_IGNORED
    dirs = frozenset(_parts(path) for path in listing.dirs)
    if () in dirs:
        return NOTHING_IGNORED  # the project folder itself is ignored
    return GitIgnored(
        frozenset(_parts(path) for path in listing.files),
        dirs,
        frozenset(_parts(path) for path in listing.tracked),
        root,
    )
