"""The policy files the loader opened while building the effective policy (#6475).

This module is the one owner of that set. The loader notes every local policy
file it reads, at any ``extends:`` depth and through a remote parent, and every
local file a cached merged policy was built from when it re-checks that file.
The install replay record keys exactly this set by content, so an edited or
removed policy file re-checks the policy instead of replaying an old verdict.
Remote policies are keyed through the policy cache. Cost: one open + full read
+ SHA-256 per opened local policy file per run (replays included), bounded by
the extends chain, so O(total policy bytes); no network; none when no policy is
in use. A stat-gated variant was rejected: an mtime-preserving edit would reuse
a stale policy.
"""

from __future__ import annotations

import contextlib
import hashlib
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path

_OPENED: dict[str, None] = {}
# Open recordings: each collects the files noted while its block runs.
_RECORDINGS: list[dict[str, None]] = []


def note_opened(path: Path | str) -> None:
    """Record that the loader opened local policy file *path*."""
    key = str(Path(path).absolute())
    _OPENED[key] = None
    for recording in _RECORDINGS:
        recording[key] = None


@contextlib.contextmanager
def recording() -> Iterator[dict[str, None]]:
    """Collect every local policy file noted inside the block, even one noted before.

    A chain walk uses it so a cached parent's local files, noted when that
    cache entry is revalidated, key the composed policy's cache entry too.
    """
    seen: dict[str, None] = {}
    _RECORDINGS.append(seen)
    try:
        yield seen
    finally:
        _RECORDINGS.remove(seen)


def identities(paths: Iterable[str]) -> dict[str, str]:
    """``{path: content identity}`` of each local policy file in *paths*."""
    return {path: content_identity(path) for path in paths}


def opened_policy_files() -> list[str]:
    """Every local policy file this process's loader opened, sorted."""
    return sorted(_OPENED)


def content_identity(path: Path | str) -> str:
    """The SHA-256 of *path*'s bytes, read as a regular file; ``""`` when unreadable.

    Reads at most the policy cache cap. A larger file gets a random identity no
    later read repeats, not a clock reading two reads can share, so it is
    re-checked every run instead of replayed.
    """
    from apm_cli.utils.path_security import open_regular_file

    from ._cache_verify import MAX_CACHE_FILE_BYTES

    try:
        with open_regular_file(Path(path), follow_links=True) as handle:
            data = handle.read(MAX_CACHE_FILE_BYTES + 1)
    except OSError:
        return ""
    if len(data) > MAX_CACHE_FILE_BYTES:
        return f"oversize:{uuid.uuid4().hex}"
    return hashlib.sha256(data).hexdigest()


def chain_file_identities(sources: list[str]) -> dict[str, str]:
    """``{path: content identity}`` of each local file level of a composed chain."""
    files = [
        str(Path(source[len("file:") :]).absolute())
        for source in sources
        if source.startswith("file:")
    ]
    return {path: content_identity(path) for path in files}


def chain_files_unchanged(recorded: object) -> bool:
    """Whether every local file a cached merged policy was built from is unchanged.

    Each file is opened again, so it joins the opened set. A cache entry with
    no local file (``None``) is unchanged; a malformed record is not.
    """
    if recorded is None:
        return True
    if not isinstance(recorded, dict):
        return False
    unchanged = True
    for path, identity in recorded.items():
        note_opened(path)
        unchanged = unchanged and content_identity(path) == identity
    return unchanged


def without_file_leaf(files: dict[str, str], leaf_source: str) -> dict[str, str]:
    """*files* minus a file leaf's own file, for the leaf's composed cache entry.

    A file leaf is re-read from disk every run, never from that entry; the entry
    is read only when the same ref resolves remotely, which that file takes no
    part in. Its local ancestors alone key it.
    """
    if not leaf_source.startswith("file:"):
        return files
    leaf = str(Path(leaf_source[len("file:") :]).absolute())
    return {path: identity for path, identity in files.items() if path != leaf}
