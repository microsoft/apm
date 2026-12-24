"""The project paths git ignores and does not track, for compile placement (#7446).

A generated folder such as ``public/`` exists in one checkout and not in another
(CI), so counting its files made ``apm compile`` place instructions differently
in each, and ``apm audit --ci`` (``agents-md-current``) judged a committed
AGENTS.md stale. Placement and coverage read these paths through
:meth:`CompileInventory.git_ignored`, so ``apm compile`` and the audit's dry-run
compile agree in every checkout.

A path is left out only on positive evidence: git itself names it (or a folder
holding it), in this exact spelling, as ignored and untracked, and no file git
tracks could be that path under another spelling (letter case, accents,
compatibility forms). In any doubt the path counts, as it did before, so a path
spelled differently from git's listing is never dropped by inference. Outside git
(or when git cannot answer) nothing is ignored, so a project that is not a git
repository compiles as before. Accepted limit: an ignored folder whose name, or a
parent's name, is stored in decomposed accents, or an ignored path that differs from a
tracked one only by case or accents, may still count, as in 1.0.0.

cost: one batched ``git ls-files`` for the ignored listing
(:func:`apm_cli.install.checkout_listing.ignored_listing`) and, when git names
anything ignored, the tracked listing personal detection shares (one more batched
call); no per-file system calls.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def _parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts


def _loose(parts: tuple[str, ...]) -> tuple[str, ...]:
    """*parts* with case, accents and compatibility forms folded away: two spellings any
    file system takes for one entry are always equal here (unrelated names may be too)."""
    return tuple(part.lower() if part.isascii() else _loose_name(part) for part in parts)


def _loose_name(name: str) -> str:
    for _ in range(2):  # folding can expose a mark, and stripping one a cased letter
        name = unicodedata.normalize("NFKD", name).replace("\u0345", "\u03b9").casefold()
        name = "".join(c for c in name if not unicodedata.combining(c))
    return unicodedata.normalize("NFKD", name).replace("\u0131", "i")


@dataclass(frozen=True)
class GitIgnored:
    """What git reports as ignored under the compile root (POSIX parts)."""

    ignored_files: frozenset[tuple[str, ...]] = frozenset()
    ignored_dirs: frozenset[tuple[str, ...]] = frozenset()
    # Every tracked file git might mean by an ignored name, and each folder holding
    # one, spelled loosely: a match is a doubt, and a doubtful path always counts.
    doubtful: frozenset[tuple[str, ...]] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.ignored_files or self.ignored_dirs)

    def _covers(self, parts: tuple[str, ...], depth: int) -> bool:
        return any(parts[:index] in self.ignored_dirs for index in range(1, depth + 1))

    def _doubted(self, parts: tuple[str, ...]) -> bool:
        return bool(self.doubtful) and _loose(parts) in self.doubtful

    def covers_directory(self, parts: tuple[str, ...]) -> bool:
        """Whether git names the directory at *parts* (or one holding it), in this exact
        spelling, as ignored, and no tracked file could be inside it."""
        return self._covers(parts, len(parts)) and not self._doubted(parts)

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether git names the file at *parts* (or a folder holding it), in this exact
        spelling, as ignored, and no tracked file could be meant by it."""
        named = parts in self.ignored_files or self._covers(parts, len(parts) - 1)
        return named and not self._doubted(parts)


NOTHING_IGNORED = GitIgnored()


def git_ignored(root: Path) -> GitIgnored:
    """The ignored, untracked paths under *root*, as git names them.

    :data:`NOTHING_IGNORED` outside a git work tree, when git cannot answer, or when
    the project folder itself is ignored (a project inside an ignored folder keeps
    every file).
    """
    from apm_cli.install.checkout_listing import (
        ListingUnknownError,
        checkout_listing,
        ignored_listing,
    )

    try:
        listing = ignored_listing(root)
        if listing is None or not (listing.dirs or listing.files):
            return NOTHING_IGNORED
        checkout = checkout_listing(root)
    except ListingUnknownError:
        return NOTHING_IGNORED
    if checkout is None or any(not _parts(path) for path in listing.dirs):
        return NOTHING_IGNORED  # the project folder itself is ignored
    return _from_listings(listing.files, listing.dirs, checkout.tracked)


def _from_listings(
    files: frozenset[str], dirs: frozenset[str], tracked: frozenset[str]
) -> GitIgnored:
    """What git names ignored (*files*, *dirs*) against what it tracks: a tracked path
    that a loose spelling of a named one could be makes that name, and each folder
    above it, a doubt."""
    named = {_loose(_parts(path)) for path in dirs | files}
    doubtful: set[tuple[str, ...]] = set()
    for path in tracked:
        loose = _loose(_parts(path))
        if any(loose[:depth] in named for depth in range(1, len(loose) + 1)):
            doubtful.update(loose[:depth] for depth in range(1, len(loose) + 1))
    return GitIgnored(
        frozenset(_parts(path) for path in files),
        frozenset(_parts(path) for path in dirs),
        frozenset(doubtful),
    )
