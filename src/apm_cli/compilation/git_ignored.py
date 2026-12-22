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

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def _parts(path: str) -> tuple[str, ...]:
    return _fold(PurePosixPath(path).parts)


def _fold(parts: tuple[str, ...]) -> tuple[str, ...]:
    """*parts* under the one normaliser git's listing and compile's paths share: Unicode
    NFC, then case-folded. Git may list a tracked file in another form than the one on
    disk (NFD names on macOS, a case-only rename on a case-insensitive checkout); a fold
    can only keep a path git lists, so the exclusion set only shrinks toward main."""
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)


@dataclass(frozen=True)
class GitIgnored:
    """What git lists under the compile root (POSIX parts); anything else is ignored."""

    kept_files: frozenset[tuple[str, ...]] = frozenset()
    kept_dirs: frozenset[tuple[str, ...]] = frozenset()
    other_dirs: frozenset[tuple[str, ...]] = frozenset()
    listed: bool = False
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
        parts = _fold(parts)
        if parts in self.kept_dirs:
            return False  # tracked wins, before any ignored match the fold may collide with
        if self._in_ignored_dir(parts):
            return True
        return not self._in_other_dir(parts)

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether the file at *parts* is ignored and untracked."""
        if not self.listed:
            return False
        parts = _fold(parts)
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
    other_dirs = frozenset(_parts(path) for path in listing.other_dirs)
    if () in other_dirs:
        return NOTHING_IGNORED  # `? ./`: the project folder itself is not committed yet
    kept_files = frozenset(_parts(path) for path in listing.tracked | listing.other_files)
    kept_dirs = {parts[:depth] for parts in kept_files for depth in range(1, len(parts))}
    kept_dirs |= {parts[:depth] for parts in other_dirs for depth in range(1, len(parts) + 1)}
    probed = sorted(
        path.rstrip("/") for path in listing.other_dirs if probe(PurePosixPath(path).parts)
    )
    try:
        ignored = ignored_under(root, probed) if probed else frozenset()
    except ListingUnknownError:
        return NOTHING_IGNORED
    ignored = _unambiguous(ignored, listing.tracked | listing.other_files | listing.other_dirs)
    return GitIgnored(
        kept_files,
        frozenset(kept_dirs),
        other_dirs,
        listed=True,
        ignored_files=frozenset(_parts(p) for p in ignored if not p.endswith("/")),
        ignored_dirs=frozenset(_parts(p.rstrip("/")) for p in ignored if p.endswith("/")),
    )


def _unambiguous(ignored: frozenset[str], listed: frozenset[str]) -> frozenset[str]:
    """*ignored* less every path whose folded form collides with a path git lists under
    another spelling (``Lib/public/`` ignored beside a listed ``lib/``): such a path is
    kept, as main keeps it, so the fold never excludes a file git lists."""
    spellings: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
    for path in listed:
        raw = PurePosixPath(path).parts
        for depth in range(1, len(raw) + 1):
            spellings.setdefault(_fold(raw[:depth]), set()).add(raw[:depth])
    kept = set()
    for path in ignored:
        raw = PurePosixPath(path.rstrip("/")).parts
        if not any(
            spellings.get(_fold(raw[:depth]), {raw[:depth]}) - {raw[:depth]}
            for depth in range(1, len(raw) + 1)
        ):
            kept.add(path)
    return frozenset(kept)
