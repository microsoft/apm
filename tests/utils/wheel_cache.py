"""The cache key of a wheel built from this tree for the entrypoint perf cells (#6578).

A cached wheel venv is reused only while every input that shapes it is unchanged:
the source tree, ``pyproject.toml``, the ``uv.lock`` pins it installs against, the
interpreter version and the platform tag. A stale venv would measure the budget
rows on the wrong code or dependency set.
"""

from __future__ import annotations

import hashlib
import sys
import sysconfig
from pathlib import Path


def wheel_cache_key(root: Path) -> str:
    """A short digest of everything the built wheel venv under *root* depends on."""
    digest = hashlib.sha256()
    digest.update(f"{sys.version_info[:3]}|{sysconfig.get_platform()}\0".encode())
    for base in ("src", "pyproject.toml", "uv.lock"):
        path = root / base
        files = [path] if path.is_file() else sorted(path.rglob("*"))
        for file in files:
            if file.is_file() and "__pycache__" not in file.parts:
                digest.update(file.relative_to(root).as_posix().encode() + b"\0")
                digest.update(file.read_bytes())
    return digest.hexdigest()[:16]
