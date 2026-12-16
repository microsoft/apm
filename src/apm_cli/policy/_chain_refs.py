"""The raw-byte identity of a local policy's ``extends:`` ancestors.

Split from :mod:`apm_cli.policy.discovery` (at its 2100-line cap, #6724). Pure over
its inputs; discovery owns fetching and merging the chain.
"""

from __future__ import annotations

import hashlib

from .discovery_support import _expand_policy_path
from .parser import load_policy


def local_ancestor_identity(leaf_ref: str, leaf_bytes: bytes) -> list[bytes]:
    """Raw-byte identity of a local policy's local ``extends:`` ancestors, in chain
    order, for the install replay record (#5547). Follows the chain the loader
    walks: the same parser, path expansion, cycle check and depth limit. A URL
    ancestor is not keyed (as for a discovered remote policy); a missing or
    unreadable one is its own state."""
    from . import inheritance as _inheritance_mod

    parts: list[bytes] = []
    visited, data = [leaf_ref], leaf_bytes
    while True:
        try:  # decoded and parsed as _load_from_file does
            parent = load_policy(data.decode("utf-8"))[0].extends
        except Exception:  # the loader refuses it; its bytes are already keyed
            return parts
        if not parent or parent == "org" or parent.startswith(("http://", "https://")):
            return parts
        if _inheritance_mod.detect_cycle(visited, parent):
            return [*parts, b"\x00cycle"]
        if len(visited) + 1 > _inheritance_mod.MAX_CHAIN_DEPTH:
            return [*parts, b"\x00depth"]
        visited.append(parent)
        try:  # the path the loader reads, ``~`` expanded; over-keying only misses
            data = _expand_policy_path(parent).read_bytes()
        except OSError:
            data = None
        if data is None:
            return [*parts, b"\x00absent"]
        parts.append(b"\x01" + hashlib.sha256(data).hexdigest().encode())
