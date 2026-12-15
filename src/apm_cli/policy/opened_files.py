"""The policy files the loader opened while building the effective policy (#6475).

This module is the one owner of that set. The loader notes every local policy
file it reads, at any ``extends:`` depth and through a remote parent, and every
local file a cached merged policy was built from when it re-checks that file.
The install replay record keys exactly this set by content, so an edited or
removed policy file re-checks the policy instead of replaying an old verdict.
Remote policies are keyed through the policy cache. Cost: one content hash per
local policy file; none when no policy is in use.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

_OPENED: dict[str, None] = {}


def note_opened(path: Path | str) -> None:
    """Record that the loader opened local policy file *path*."""
    _OPENED[str(Path(path).absolute())] = None


def opened_policy_files() -> list[str]:
    """Every local policy file this process's loader opened, sorted."""
    return sorted(_OPENED)


def content_identity(path: Path | str) -> str:
    """The SHA-256 of *path*'s bytes, read as a regular file; ``""`` when unreadable."""
    from apm_cli.utils.path_security import read_regular_file

    try:
        data = read_regular_file(Path(path), follow_links=True)
    except OSError:
        return ""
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
