"""Which kind of policy a ``--policy`` reference names, and where a local leaf is cached.

A reference that reads as a remote policy (``org``, ``owner/repo``,
``host/owner/repo``) and also names an existing local file is ambiguous: it is
refused, never read as either. Only a clear path form (``./``, ``/``, ``~`` or
a ``.yml``/``.yaml`` name) reads as a file. A local file leaf is cached under
``file:`` plus its resolved path, so its entry can never answer a remote lookup.
"""

from __future__ import annotations

import os
from pathlib import Path

from .discovery_support import PolicyFetchResult


def _reads_as_remote(ref: str) -> bool:
    if ref == "org":
        return True
    if ref.startswith((".", "/", "~", "https://", "http://")) or "\\" in ref:
        return False
    return "/" in ref and not ref.lower().endswith((".yml", ".yaml"))


def ambiguous_policy_ref(ref: str, path: Path) -> PolicyFetchResult | None:
    """The refusal for *ref* when it reads as a remote policy and names a file at *path*."""
    if not (_reads_as_remote(ref) and path.is_file()):
        return None
    return PolicyFetchResult(
        error=(
            f"Policy reference '{ref}' names both a local file and a policy repository; "
            "prefix ./ to use the file, or remove it"
        ),
        source=f"file:{ref}",
        outcome="cache_miss_fetch_fail",
    )


def leaf_cache_key(leaf_source: str, cache_ref: str) -> str:
    """The cache key of a composed leaf: a local file keys by its resolved path."""
    if leaf_source.startswith("file:"):
        return "file:" + os.path.realpath(leaf_source.removeprefix("file:"))
    return cache_ref
