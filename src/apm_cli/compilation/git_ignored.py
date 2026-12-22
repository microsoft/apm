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


def _parts(path: str, fold: bool = True) -> tuple[str, ...]:
    return _norm(PurePosixPath(path).parts, fold)


def _norm(parts: tuple[str, ...], fold: bool) -> tuple[str, ...]:
    """*parts* under the one normaliser git's listing and compile's paths share: Unicode
    NFC always (git on macOS lists precomposed names while the disk may hold NFD ones),
    then case-folded on a case-insensitive checkout, where a case-only rename leaves git
    listing another case and two spellings are one file. On a case-sensitive checkout
    git's case is the disk's, so case twins stay apart."""
    nfc = tuple(unicodedata.normalize("NFC", part) for part in parts)
    return tuple(part.casefold() for part in nfc) if fold else nfc


@dataclass(frozen=True)
class GitIgnored:
    """What git lists under the compile root (POSIX parts); anything else is ignored."""

    kept_files: frozenset[tuple[str, ...]] = frozenset()
    kept_dirs: frozenset[tuple[str, ...]] = frozenset()
    other_dirs: frozenset[tuple[str, ...]] = frozenset()
    listed: bool = False
    # Case-insensitive checkout: :func:`_norm` also folds case; else case is exact.
    fold: bool = False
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
        parts = _norm(parts, self.fold)
        if parts in self.kept_dirs:
            return False  # tracked wins, before any ignored match the fold may collide with
        if self._in_ignored_dir(parts):
            return True
        return not self._in_other_dir(parts)

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether the file at *parts* is ignored and untracked."""
        if not self.listed:
            return False
        parts = _norm(parts, self.fold)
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
    fold = _folding(root, listing.tracked | listing.other_files)
    other_dirs = frozenset(_parts(path, fold) for path in listing.other_dirs)
    if () in other_dirs:
        return NOTHING_IGNORED  # `? ./`: the project folder itself is not committed yet
    kept_files = frozenset(_parts(path, fold) for path in listing.tracked | listing.other_files)
    kept_dirs = {parts[:depth] for parts in kept_files for depth in range(1, len(parts))}
    kept_dirs |= {parts[:depth] for parts in other_dirs for depth in range(1, len(parts) + 1)}
    probed = sorted(
        path.rstrip("/") for path in listing.other_dirs if probe(PurePosixPath(path).parts)
    )
    try:
        ignored = ignored_under(root, probed) if probed else frozenset()
    except ListingUnknownError:
        return NOTHING_IGNORED
    return GitIgnored(
        kept_files,
        frozenset(kept_dirs),
        other_dirs,
        listed=True,
        fold=fold,
        ignored_files=frozenset(_parts(p, fold) for p in ignored if not p.endswith("/")),
        ignored_dirs=frozenset(_parts(p.rstrip("/"), fold) for p in ignored if p.endswith("/")),
    )


def _folding(root: Path, listed: frozenset[str]) -> bool:
    """Whether this checkout's file system is case-insensitive: a listed path that
    exists is also found under another case. One or two ``lstat`` calls; with no listed
    path that changes under a case swap, exact spelling is safe."""
    for path in sorted(listed):
        swapped = path.swapcase()
        if swapped == path:
            continue
        if os.path.lexists(root / path):
            return os.path.lexists(root / swapped)
    return False
