"""Expand the lockfile's claimed paths into the files a generated marking lists (#6489).

Split from :mod:`apm_cli.install.helpers.gitattributes`, the generated-marking
owner, which calls :func:`_expand_claims` and stays the only caller: this module
walks claimed directories without following links and decides nothing else.
"""

from __future__ import annotations

import bisect
import os
import stat
from collections.abc import Iterable
from pathlib import Path


class _UnlistedClaim(OSError):
    """A claimed directory, or a directory below it, could not be listed."""


def _files_below(
    project_root: Path, claim: str, *, directory: bool = False
) -> tuple[str, ...] | None:
    """The regular files under directory *claim*, or None when it is no real directory.

    One ``lstat`` decides an ordinary file claim. Only a real directory has its
    ancestors checked, its containment asserted and is walked; no link (a
    symlink or a Windows junction) is ever followed, so every file found lies
    inside *project_root* (#6489). A directory that cannot be listed, or an
    entry below it that cannot be inspected, raises :class:`_UnlistedClaim`;
    a claim whose own type cannot be inspected stays a file claim, unless it was
    recorded as a *directory* (a trailing '/'): then it is unlisted too.
    """
    from ...security.gate import is_vcs_metadata_name
    from ...utils.path_security import PathTraversalError, ensure_path_within, is_link_stat

    def plain(path: str, *, walked: bool = False) -> os.stat_result | None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as error:
            if walked:  # an entry that exists but cannot be inspected is not absent
                raise _UnlistedClaim(f"could not inspect '{path}'") from error
            return None
        return None if is_link_stat(info) else info

    full = plain(os.path.join(project_root, *claim.split("/")), walked=directory)
    if full is None or not stat.S_ISDIR(full.st_mode):
        return None
    parts = claim.split("/")
    for depth in range(1, len(parts)):
        if plain(os.path.join(project_root, *parts[:depth])) is None:
            return None
    try:
        ensure_path_within(Path(project_root, *parts), project_root)
    except PathTraversalError:
        return None
    found: list[str] = []
    pending = [(os.path.join(project_root, *parts), claim)]
    while pending:
        folder, rel = pending.pop()
        try:
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError as error:
            raise _UnlistedClaim(f"could not list '{rel}'") from error
        for name in names:
            if is_vcs_metadata_name(name):
                continue  # a nested repository's internals are never marked
            info = plain(os.path.join(folder, name), walked=True)
            if info is None:
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append((os.path.join(folder, name), f"{rel}/{name}"))
            elif stat.S_ISREG(info.st_mode):
                found.append(f"{rel}/{name}")
    return tuple(found)


def _expand_claims(
    project_root: Path,
    paths: list[str],
    hashed: set[str],
    kept: Iterable[str],
    directories: set[str],
) -> tuple[list[str], list[str]]:
    """Each claim's files, and the claimed directories that could not be listed.

    A directory claim stands for its real files unless a FILE claim lies below
    it; then its claims list it. A hashed file claim below a directory is known
    before any walk, so that directory is never listed (the common skill lock).
    A nested directory claim never hides its ancestor's own files, and reuses
    the ancestor's walk instead of listing a folder twice (#6489). A claim
    recorded as a directory is never a file claim: missing, it lists nothing;
    uninspectable, it is unlisted, so it never prunes its ancestor.
    """
    by_hash = sorted(hashed)
    listing: dict[str, tuple[str, ...] | None] = {}
    walked: dict[str, frozenset[str]] = {}
    unlisted: list[str] = []
    for path in paths:  # sorted: an ancestor is listed before its descendants
        parts = path.split("/")
        owner = next(
            (a for a in ("/".join(parts[:d]) for d in range(1, len(parts))) if a in walked), None
        )
        listed_as_file = owner is not None and path in walked[owner] and path not in directories
        if path in hashed or listed_as_file:
            listing[path] = None
            continue
        if _has_below(by_hash, path):
            listing[path] = ()  # listed by its hashed claims, pruned below
            continue
        if owner is not None:
            below = tuple(f for f in listing[owner] or () if f.startswith(f"{path}/"))
            if below:
                listing[path] = below
                continue
        try:
            listing[path] = _files_below(project_root, path, directory=path in directories)
            if listing[path] is None and path in directories:
                listing[path] = ()
        except _UnlistedClaim:
            unlisted.append(path)
            listing[path] = tuple(p for p in kept if p.startswith(f"{path}/"))
            continue
        if listing[path] is not None:
            walked[path] = frozenset(listing[path] or ())
    files = sorted(path for path, below in listing.items() if below is None)
    pruned = {
        path for path, below in listing.items() if below is not None and _has_below(files, path)
    }
    expanded = {
        f
        for path, below in listing.items()
        if path not in pruned
        for f in ((path,) if below is None else below)
    }
    return sorted(expanded), [path for path in unlisted if path not in pruned]


def _has_below(ordered: list[str], directory: str) -> bool:
    """Whether sorted *ordered* holds a path below *directory*."""
    at = bisect.bisect_left(ordered, f"{directory}/")
    return at < len(ordered) and ordered[at].startswith(f"{directory}/")
