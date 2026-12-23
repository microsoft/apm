"""The project paths git ignores and does not track, for compile placement (#7446).

A generated folder such as ``public/`` exists in one checkout and not in another
(CI), so counting its files made ``apm compile`` place instructions differently
in each, and ``apm audit --ci`` (``agents-md-current``) judged a committed
AGENTS.md stale. Placement and coverage read these paths through
:meth:`CompileInventory.git_ignored`, so ``apm compile`` and the audit's dry-run
compile agree in every checkout.

A path is left out only on positive evidence: git itself names it (or a folder
holding it) as ignored and untracked. A tracked file counts even when an ignore
rule matches it. Anything git does not name counts, as it did before, so a
path spelled differently from git's listing is never dropped by inference. Outside
git (or when git cannot answer) nothing is ignored, so a project that is not a git
repository compiles as before. Known limit: on Windows with core.ignorecase off, a
tracked file renamed only in case can be missed when the first ignored name does
not survive a case swap (for example one with a sharp s).

cost: one batched ``git ls-files`` per compile
(:func:`apm_cli.install.checkout_listing.ignored_listing`); on a case-insensitive
disk, when an ignored path is found under its swapped case too, a second batched
call (the shared tracked listing) so a file tracked under another case still
counts; a path whose name is not in Unicode NFC costs two ``lstat`` calls to prove
it is the entry git lists precomposed (macOS).
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, field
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
    # Tracked files under an ignored folder git reached through another spelling
    # (case-folded key -> the index's spelling); see :func:`_tracked_elsewhere`.
    elsewhere: dict[tuple[str, ...], tuple[str, ...]] = field(default_factory=dict, compare=False)

    def __bool__(self) -> bool:
        return bool(self.ignored_files or self.ignored_dirs)

    def _under_ignored_dir(self, parts: tuple[str, ...], depth: int) -> bool:
        return any(parts[:index] in self.ignored_dirs for index in range(1, depth + 1))

    def _names_file(self, parts: tuple[str, ...]) -> bool:
        if parts in self.tracked:
            return False  # tracked wins, even when an ignore rule matches it
        if parts in self.ignored_files:
            return not self._holds_tracked(parts)
        return self._under_ignored_dir(parts, len(parts) - 1) and not self._holds_tracked(parts)

    def _holds_tracked(self, parts: tuple[str, ...]) -> bool:
        """Whether *parts* is, or holds, a file the index tracks under another spelling
        (proved the same entry on disk), inside a folder git called ignored."""
        if not self.elsewhere or self.root is None:
            return False
        folded = tuple(part.casefold() for part in parts)
        for key, spelled in self.elsewhere.items():
            if key[: len(folded)] == folded:
                here = _identity(self.root.joinpath(*parts))
                if here is not None and here == _identity(
                    self.root.joinpath(*spelled[: len(parts)])
                ):
                    return True
        return False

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
        and untracked, and it holds no file the index tracks under another spelling
        (git can call such a folder ignored when ``core.ignorecase`` is off)."""
        if not self or not parts:
            return False
        if self._under_ignored_dir(parts, len(parts)):
            return not self._holds_tracked(parts)
        composed = self._composed(parts)
        return (
            composed is not None
            and self._under_ignored_dir(composed, len(composed))
            and self._same_entry(parts, composed)
            and not self._holds_tracked(parts)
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
    try:
        elsewhere = _tracked_elsewhere(root, listing.dirs | listing.files)
    except ListingUnknownError:
        return NOTHING_IGNORED
    return GitIgnored(
        frozenset(_parts(path) for path in listing.files),
        dirs,
        frozenset(_parts(path) for path in listing.tracked),
        root,
        elsewhere,
    )


def _tracked_elsewhere(
    root: Path, ignored: frozenset[str]
) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Tracked files at or inside a path git calls ignored, keyed case-folded (#7478 review).

    On a case-insensitive disk with ``core.ignorecase`` off, git names a folder renamed
    only in case (``lib/``) as ignored while the index still holds ``Lib/p.md``: the
    folder must not cover it. Asked only when an ignored path is found under its
    swapped case too (the same entry), so never on a case-sensitive disk. cost: two
    ``lstat``; on a case-insensitive disk one more batched ``git ls-files``, the
    tracked listing personal detection shares.
    """
    from apm_cli.install.checkout_listing import checkout_listing

    cased = min((path for path in ignored if path.swapcase() != path), default=None)
    if cased is None:
        return {}
    here = _identity(root / cased)
    if here is None or here != _identity(root / cased.swapcase()):
        return {}
    listing = checkout_listing(root)  # ListingUnknownError: the caller keeps every file
    folded_ignored = {tuple(part.casefold() for part in _parts(path)) for path in ignored}
    found: dict[tuple[str, ...], tuple[str, ...]] = {}
    for path in listing.tracked if listing is not None else ():
        parts = _parts(path)
        folded = tuple(part.casefold() for part in parts)
        if any(folded[:depth] in folded_ignored for depth in range(1, len(folded) + 1)):
            found[folded] = parts
    return found
