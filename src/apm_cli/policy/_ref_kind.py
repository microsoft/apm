"""Which kind of policy a ``--policy`` reference names, and where a local leaf is cached.

A reference that reads as a remote policy (``org``, ``owner/repo``,
``host/owner/repo``) and also names an existing local file is ambiguous: it is
refused, never read as either. Only a clear path form (``./``, ``/``, ``~`` or
a ``.yml``/``.yaml`` name) reads as a file. A local file leaf is cached under
``file:`` plus its resolved path, so its entry can never answer a remote lookup.
"""

from __future__ import annotations

import os
from collections.abc import Callable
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


def unambiguous_local_path(ref: str) -> bool:
    """True when *ref* can only be a local path (``owner/name.yml`` stays a repo ref)."""
    if ref.startswith(("https://", "http://")):
        return False
    if ref.startswith((".", "/", "~")) or "\\" in ref or Path(ref).is_absolute():
        return True
    return "/" not in ref and ref.lower().endswith((".yml", ".yaml"))


def local_override(
    ref: str, path: Path, *, load: Callable[[Path], PolicyFetchResult]
) -> PolicyFetchResult | None:
    """The result of a ``--policy`` *ref* read as a local file, or None for a remote ref.

    An ambiguous ref is refused; a URL is never shadowed by a checkout file
    such as ``https:/host/p.yml``; a clear path that names no file is absent.
    """
    if (refused := ambiguous_policy_ref(ref, path)) is not None:
        return refused
    if ref.startswith(("http://", "https://")):
        return None
    if path.is_file():
        return load(path)
    if unambiguous_local_path(ref):
        kind = "path is not a file" if path.exists() else "file not found"
        return PolicyFetchResult(
            error=f"Policy {kind}: {ref}",
            source=f"file:{ref}",
            outcome="absent",
            not_found=True,
        )
    return None


def leaf_cache_key(leaf_source: str, cache_ref: str) -> str:
    """The cache key of a composed leaf: a local file keys by its resolved path."""
    if leaf_source.startswith("file:"):
        return "file:" + os.path.realpath(leaf_source.removeprefix("file:"))
    return cache_ref


def extends_from(ref: str, referrer_source: str) -> str:
    """The ``extends:`` *ref* of the policy loaded from *referrer_source*, as the chain
    fetches it. In a local policy file, a ``./`` or ``../`` ref names the file beside
    it, as in the admin file, never one under the working directory (#7087); any other
    ref, or one in a URL or repository policy, is kept as written."""
    if not referrer_source.startswith("file:"):
        return ref
    if not ref.replace("\\", "/").startswith(("./", "../")):
        return ref
    from .admin_source import _resolve_local_extends

    # No lexical collapse of "..": the OS resolves it from a link's real target, as
    # the admin file's parents do, so the path names the parent the OS reads.
    referrer = Path(referrer_source.removeprefix("file:")).absolute()
    return str(_resolve_local_extends(referrer, ref))
