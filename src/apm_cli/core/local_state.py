"""The one owner of a root's ``.apm-local`` folder and its ignore-everything rules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path


def ensure_local_state(state_dir: Path, check: Callable[[], None] = lambda: None) -> None:
    """Create *state_dir* (a root's ``.apm-local``) with its ignore-everything rules, once.

    *check* runs after the folder exists, before its rules are read or written.
    """
    from apm_cli.integration.write_seam import atomic_write_text, mkdir

    mkdir(state_dir, mode=0o700, parents=True, exist_ok=True)
    ignore = state_dir / ".gitignore"
    check()
    if ignore.exists():
        if ignore.read_bytes() != b"*\n":
            raise ValueError(
                f"Refusing to replace existing installation identity ignore rules: {ignore}. "
                "Preserve this directory's contents and move it aside before retrying."
            )
    else:
        atomic_write_text(ignore, "*\n", new_file_mode=0o600, create_only=True)
