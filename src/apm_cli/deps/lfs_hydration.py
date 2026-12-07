"""Git LFS files in installed packages (#5828).

APM's caches hold no Git LFS objects, and every checkout runs with
``git_lfs_pin_args``, so an LFS-tracked file lands as its committed pointer:
the exact blob bytes ``cache/checkout_verify`` proves. This module is the one
owner that finds those pointers in a materialized package and reports each one
once, so a package never ships a pointer file silently.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.utils.paths import portable_relpath

# The git-lfs pointer spec caps a pointer file at 1024 bytes.
_POINTER_MAX_BYTES = 1024
_POINTER_RE = re.compile(
    rb"\Aversion https://git-lfs\.github\.com/spec/v1\n"
    rb"(?:ext-[^\n]*\n)*"
    rb"oid sha256:(?P<oid>[0-9a-f]{64})\n"
    rb"size (?P<size>0|[1-9][0-9]{0,18})\n\Z"
)
_FIX_HINT = (
    "Install Git LFS (https://git-lfs.com), run 'git lfs install', confirm access "
    "to the repository's LFS storage, then run 'apm install' again."
)

_reported: set[tuple[str, str]] = set()
_reported_lock = threading.Lock()


@dataclass(frozen=True)
class LfsPointer:
    """One LFS pointer file found in a package (package-relative POSIX path)."""

    path: str
    oid: str
    size: int


def parse_lfs_pointer(data: bytes) -> tuple[str, int] | None:
    """Return ``(oid, size)`` when *data* is a git-lfs v1 pointer, else ``None``."""
    if len(data) > _POINTER_MAX_BYTES:
        return None
    match = _POINTER_RE.match(data)
    if match is None:
        return None
    return match.group("oid").decode("ascii"), int(match.group("size"))


def find_lfs_pointers(package_dir: Path) -> tuple[LfsPointer, ...]:
    """Every regular file in *package_dir* that holds an LFS pointer, sorted."""
    found: list[LfsPointer] = []
    for path in package_dir.rglob("*"):
        if ".git" in path.relative_to(package_dir).parts:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            if path.stat().st_size > _POINTER_MAX_BYTES:
                continue
            parsed = parse_lfs_pointer(path.read_bytes())
        except OSError:
            continue
        if parsed is not None:
            found.append(LfsPointer(portable_relpath(path, package_dir), *parsed))
    return tuple(sorted(found, key=lambda pointer: pointer.path))


def report_lfs_pointers(
    package_dir: Path, package: str, install_logger: Any = None
) -> tuple[LfsPointer, ...]:
    """Warn once per pointer file left in *package_dir*; return the pointers."""
    pointers = find_lfs_pointers(package_dir)
    for pointer in pointers:
        with _reported_lock:
            if (package, pointer.path) in _reported:
                continue
            _reported.add((package, pointer.path))
        message = (
            f"{pointer.path} is a Git LFS pointer, not the file content: "
            "install Git LFS, run 'git lfs install', then 'apm install' again"
        )
        if install_logger is not None:
            install_logger.diagnostics.warn(message, package=package, detail=_FIX_HINT)
        else:
            from apm_cli.utils.console import _rich_warning

            _rich_warning(f"{package}: {message}. {_FIX_HINT}", symbol="warning")
    return pointers
