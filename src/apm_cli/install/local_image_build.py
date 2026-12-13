"""A local package image written from ONE strict read of its source (#5838 L1 car 1).

Resolve used to copy a local package into ``apm_modules`` file by file and then
walk and hash that copy again to record its digests. When the source is a tree
of regular, singly-linked files (no link, special file, hard link or version
control metadata), the image is written from the bytes one strict scan read
and hashed: the digests describe exactly the bytes written, and the copy is
never re-read. Anything else keeps the dereferencing copy.

File and directory modes (plus owner read/write) and times follow the source,
as the dereferencing copy's ``copy2``/``copystat`` keep them.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

_MEMO = "local-image-scans"
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


def _modelled(scan: Any) -> bool:
    from apm_cli.security.gate import is_vcs_metadata_name

    if scan.regular is None or scan.stats is None or set(scan.regular) != scan.payload:
        return False
    return not any(is_vcs_metadata_name(part) for rel in scan.stats for part in rel.split("/"))


def _write_file(path: str, data: bytes, info: os.stat_result) -> None:
    fd = os.open(path, _NEW_FILE, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"short write: {path}")
            view = view[written:]
        os.fchmod(fd, stat.S_IMODE(info.st_mode) | stat.S_IRUSR | stat.S_IWUSR)
        os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
    finally:
        os.close(fd)


def scan_modelled_source(source: Path) -> Any:
    """One strict scan of *source* when one read models it, else None (POSIX only)."""
    from apm_cli.utils.content_hash import scan_package_tree

    if os.name == "nt":
        return None
    scan = scan_package_tree(source, strict=True)
    return scan if _modelled(scan) else None


def build_image_from_source(source: Path, install_path: Path) -> bool:
    """Write *install_path* (absent) from one strict scan of *source*; False to copy instead.

    On success the scan is kept for this command, keyed by *install_path*, so
    the digests resolve records are those of the bytes written.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.utils.content_hash import scan_package_tree

    if os.name == "nt":
        return False
    scan = scan_package_tree(source, strict=True)
    if not _modelled(scan):
        return False
    root = os.fspath(install_path)
    dirs = sorted(rel for rel, info in scan.stats.items() if stat.S_ISDIR(info.st_mode))
    os.mkdir(root)
    for rel in dirs:
        os.mkdir(os.path.join(root, *rel.split("/")))
    for rel in sorted(scan.payload):
        _write_file(os.path.join(root, *rel.split("/")), scan.kept[rel], scan.stats[rel])
    for rel in reversed(dirs):  # after their files: writing a child moves the dir's mtime
        info = scan.stats[rel]
        path = os.path.join(root, *rel.split("/"))
        os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IRWXU)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    memo = invocation_memo(_MEMO)
    if memo is not None:
        memo[root] = (source, scan)
    return True


def forget_source_scan(install_path: Path) -> None:
    """Drop the scan kept for *install_path*: the image is being rewritten or removed."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo:
        memo.pop(os.fspath(install_path), None)


def take_source_scan(install_path: Path) -> tuple[Path, Any] | None:
    """``(source, scan)`` *install_path* was written from this command, once; None otherwise.

    Taken (not peeked) because validation normalizes the image next: after
    that the scan no longer describes the directory.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    return memo.pop(os.fspath(install_path), None) if memo else None
