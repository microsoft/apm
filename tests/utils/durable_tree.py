"""The one durable-tree helper behind every full-state oracle.

A command that fails or is refused must leave every durable file byte-identical
(P-LAW-transaction.failed_command_preserves_state, P-INV-I7). The only file a
refused command may leave behind is the cross-process lifecycle lock: an EMPTY
regular file named exactly ``.apm-lifecycle.lock`` (owner
cross-process-lifecycle-serialization). A lock file with content, a link with
that name, or any other new or changed file still counts as a change.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path

LIFECYCLE_LOCK_NAME = ".apm-lifecycle.lock"


def is_lifecycle_lock(path: Path) -> bool:
    """True only for an empty regular (non-link) file named ``.apm-lifecycle.lock``."""
    return (
        path.name == LIFECYCLE_LOCK_NAME
        and not path.is_symlink()
        and path.is_file()
        and path.stat().st_size == 0
    )


_SPECIAL_KINDS = (
    (stat.S_ISFIFO, b"special:fifo"),
    (stat.S_ISSOCK, b"special:socket"),
    (stat.S_ISCHR, b"special:char-device"),
    (stat.S_ISBLK, b"special:block-device"),
)


def _special_kind(path: Path) -> bytes | None:
    """The kind of a special file, from ``lstat`` only (a FIFO is never opened)."""
    mode = path.lstat().st_mode
    return next((kind for test, kind in _SPECIAL_KINDS if test(mode)), None)


def durable_tree(root: Path, *, exclude: Sequence[str] = (".git",)) -> dict[str, bytes]:
    """Map every file under *root* to a tagged value: ``file:<bytes>``,
    ``symlink:<target>`` or, for a FIFO, socket or device, ``special:<kind>``.

    The tags keep the kinds apart, so replacing one kind with another is a
    change even when a regular file holds another kind's encoding.

    *exclude* lists root-relative path prefixes that are not durable state (git
    metadata, module caches). Empty lifecycle lock files are never listed, so a
    directory that holds only one is invisible too.
    """
    tree: dict[str, bytes] = {}
    if not root.exists():
        return tree
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if any(rel == part or rel.startswith(f"{part}/") for part in exclude):
            continue
        if path.is_symlink():
            tree[rel] = b"symlink:" + os.readlink(path).encode()
        elif path.is_file():
            if not is_lifecycle_lock(path):
                tree[rel] = b"file:" + path.read_bytes()
        elif (kind := _special_kind(path)) is not None:
            tree[rel] = kind
    return tree
