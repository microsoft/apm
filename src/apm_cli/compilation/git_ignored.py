"""The project paths git ignores and does not track, for compile placement (#7446).

A generated folder such as ``public/`` exists in one checkout and not in another
(CI), so counting its files made ``apm compile`` place instructions differently
in each, and ``apm audit --ci`` (``agents-md-current``) judged a committed
AGENTS.md stale. Placement and coverage read these paths through
:meth:`CompileInventory.git_ignored`, so ``apm compile`` and the audit's dry-run
compile agree in every checkout. A tracked file always counts, even inside an
ignored-looking folder. Outside git (or when git cannot answer) nothing is
ignored, so a project that is not a git repository compiles as before.

cost: none of its own; it reads the compile's one checkout listing
(:mod:`apm_cli.install.checkout_listing`), shared with personal detection.
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def _parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts


@dataclass(frozen=True)
class Spelling:
    """How git's listing and compile's paths meet. Exact bytes by default; a form is
    normalised only where the checkout's file system aliases it (:func:`_aliases`): NFC
    where git lists a precomposed name the disk holds decomposed (macOS), case-folded
    where a case-only rename leaves git listing another case. A key under which git
    lists two or more spellings names distinct entries, so it stays exact: no entry
    git lists under its own spelling is hidden by another entry's ignore rule."""

    nfc: bool = False
    fold: bool = False
    ambiguous: frozenset[tuple[str, ...]] = frozenset()

    def _norm(self, parts: tuple[str, ...]) -> tuple[str, ...]:
        if self.nfc:
            parts = tuple(unicodedata.normalize("NFC", part) for part in parts)
        return tuple(part.casefold() for part in parts) if self.fold else parts

    def key(self, parts: tuple[str, ...]) -> tuple[str, ...]:
        if not (self.nfc or self.fold):
            return parts
        normal = self._norm(parts)
        for depth in range(1, len(parts) + 1):
            if normal[:depth] in self.ambiguous:
                return normal[: depth - 1] + parts[depth - 1 :]
        return normal

    def with_ambiguous(self, listed: frozenset[str]) -> Spelling:
        if not (self.nfc or self.fold):
            return self
        spellings: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
        for path in listed:
            parts = _parts(path)
            normal = self._norm(parts)
            for depth in range(1, len(parts) + 1):
                spellings.setdefault(normal[:depth], set()).add(parts[:depth])
        ambiguous = frozenset(key for key, raw in spellings.items() if len(raw) > 1)
        return Spelling(self.nfc, self.fold, ambiguous)


@dataclass(frozen=True)
class GitIgnored:
    """What git lists under the compile root (POSIX parts); anything else is ignored."""

    kept_files: frozenset[tuple[str, ...]] = frozenset()
    kept_dirs: frozenset[tuple[str, ...]] = frozenset()
    other_dirs: frozenset[tuple[str, ...]] = frozenset()
    listed: bool = False
    spelling: Spelling = Spelling()
    # Ignored files and folders inside an untracked folder git collapsed.
    ignored_files: frozenset[tuple[str, ...]] = frozenset()
    ignored_dirs: frozenset[tuple[str, ...]] = frozenset()

    def _in_ignored_dir(self, parts: tuple[str, ...]) -> bool:
        return any(parts[:depth] in self.ignored_dirs for depth in range(1, len(parts) + 1))

    def __bool__(self) -> bool:
        return self.listed

    def _in_other_dir(self, parts: tuple[str, ...]) -> bool:
        return any(parts[:depth] in self.other_dirs for depth in range(1, len(parts) + 1))

    def covers_directory(self, parts: tuple[str, ...]) -> bool:
        """Whether the directory at *parts* holds nothing git tracks or would add."""
        if not self.listed or not parts:
            return False
        parts = self.spelling.key(parts)
        if parts in self.kept_dirs:
            return False  # tracked wins, before any ignored match the fold may collide with
        if self._in_ignored_dir(parts):
            return True
        return not self._in_other_dir(parts)

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether the file at *parts* is ignored and untracked."""
        if not self.listed:
            return False
        parts = self.spelling.key(parts)
        if parts in self.kept_files:
            return False  # tracked wins, before any ignored match the fold may collide with
        if parts in self.ignored_files or self._in_ignored_dir(parts[:-1]):
            return True
        return not self._in_other_dir(parts[:-1])


NOTHING_IGNORED = GitIgnored()


def _visible(parts: tuple[str, ...]) -> bool:
    return not any(part.startswith(".") for part in parts)


def git_ignored(root: Path, probe: Callable[[tuple[str, ...]], bool] = _visible) -> GitIgnored:
    """The ignored, untracked paths under *root*, from the compile's checkout listing.

    :data:`NOTHING_IGNORED` outside a git work tree, when git cannot answer, when git
    lists nothing under *root* (a project inside an ignored folder keeps every file), or
    when the project folder itself is untracked (``? ./``, not committed yet). Inside a
    collapsed untracked folder *probe* accepts (one placement reads: not a hidden
    output folder such as ``.codex/``), one more batched call names what git ignores.
    """
    from apm_cli.install.checkout_listing import (
        ListingUnknownError,
        checkout_listing,
        ignored_under,
    )

    try:
        listing = checkout_listing(root)
    except ListingUnknownError:
        return NOTHING_IGNORED
    if listing is None or not (listing.tracked or listing.other_files or listing.other_dirs):
        return NOTHING_IGNORED
    if any(not _parts(path) for path in listing.other_dirs):
        return NOTHING_IGNORED  # `? ./`: the project folder itself is not committed yet
    probed = sorted(
        path.rstrip("/") for path in listing.other_dirs if probe(PurePosixPath(path).parts)
    )
    try:
        ignored = ignored_under(root, probed) if probed else frozenset()
    except ListingUnknownError:
        return NOTHING_IGNORED
    present = listing.tracked | listing.other_files | listing.other_dirs
    spelling = _aliases(root, present).with_ambiguous(
        present | frozenset(path.rstrip("/") for path in ignored)
    )

    def key(path: str) -> tuple[str, ...]:
        return spelling.key(_parts(path.rstrip("/")))

    other_dirs = frozenset(key(path) for path in listing.other_dirs)
    kept_files = frozenset(key(path) for path in listing.tracked | listing.other_files)
    kept_dirs = {parts[:depth] for parts in kept_files for depth in range(1, len(parts))}
    kept_dirs |= {parts[:depth] for parts in other_dirs for depth in range(1, len(parts) + 1)}
    return GitIgnored(
        kept_files,
        frozenset(kept_dirs),
        other_dirs,
        listed=True,
        spelling=spelling,
        ignored_files=frozenset(key(p) for p in ignored if not p.endswith("/")),
        ignored_dirs=frozenset(key(p) for p in ignored if p.endswith("/")),
    )


def _other_form(path: str) -> str:
    nfc = unicodedata.normalize("NFC", path)
    return unicodedata.normalize("NFD", path) if nfc == path else nfc


def _other_case(path: str) -> str:
    swapped = path.swapcase()
    return swapped if swapped.swapcase() == path else path


def _aliases(root: Path, listed: frozenset[str]) -> Spelling:
    """Which spellings the file system under *root* aliases (#7446 review): Unicode
    forms and case, each proved by identity. cost: at most four ``lstat`` per compile,
    two per form, and no git call."""
    return Spelling(
        nfc=_same_entry(root, listed, _other_form), fold=_same_entry(root, listed, _other_case)
    )


def _same_entry(root: Path, listed: frozenset[str], variant: Callable[[str], str]) -> bool:
    """Whether the first listed path *variant* changes is the very entry the variant
    names: the same ``(st_dev, st_ino)``. A real twin (another inode), an inode of 0 (a
    volume that reports none proves nothing), a missing path or variant, or no
    candidate at all keeps exact spelling."""
    path = min((path for path in listed if variant(path) != path), default=None)
    if path is None:
        return False
    try:
        here, there = os.lstat(root / path), os.lstat(root / variant(path))
    except OSError:
        return False
    return bool(here.st_ino) and (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)
