"""A NEW deployed directory built in one pass from verified bytes (#5838 L1 car 2).

When a skill directory is deployed where nothing exists yet and every member
it admits is served by a sealed image (bytes read and verified once this
command), the directory is built under a sibling temp name and published with
ONE rename: no file is visible under its final name half-written, no per-file
collision, containment or edit proof is needed for entries this run created,
and the journal seals the directory with the digests of the bytes written
instead of reading the tree back. Anything else takes the per-file path.
"""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


def _write(path: str, data: bytes, info: os.stat_result) -> None:
    fd = os.open(path, _NEW_FILE, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"short write: {path}")
            view = view[written:]
        # copy2's metadata: the source's mode bits and times.
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
    finally:
        os.close(fd)


def served_members(
    listing: Iterator[tuple[str, list[str]]],
    source: Path,
    entry: Callable[[Path], str],
    destination: Path,
    write_allowed: Callable[[str], bool] | None,
) -> list[tuple[str, Path, bytes, str]] | None:
    """``(relative path, source, bytes, digest)`` of every admitted member, or None.

    None unless each member is served from a seal and allowed to be written.
    """
    from apm_cli.utils.paths import relative_to
    from apm_cli.utils.sealed_files import member_digest, sealed

    members = []
    for directory, filenames in listing:
        for name in filenames:
            source_file = Path(directory) / name
            data = sealed(source_file)
            digest = member_digest(source_file)
            if data is None or not digest:
                return None
            rel = relative_to(source_file, source).as_posix()
            if write_allowed is not None and not write_allowed(entry(destination / rel)):
                return None
            members.append((rel, source_file, data, digest))
    return members or None


def build_fresh_directory(
    destination: Path, members: list[tuple[str, Path, bytes, str]]
) -> list[Path] | None:
    """Build *destination* (absent) from *members*; the written paths, or None if occupied.

    The journal records the directory before anything is created (rollback
    removes it whole) and seals it with the states of the bytes written.
    """
    from apm_cli.integration import write_seam
    from apm_cli.utils.path_security import has_symlink_component

    parent = destination.parent
    if os.path.lexists(destination) or not parent.is_dir() or parent.is_symlink():
        return None
    if has_symlink_component(parent.parent, parent):
        return None
    write_seam.record_before_mkdir(destination)
    temp = parent / f".{destination.name}.apm-{os.getpid()}-{secrets.token_hex(4)}"
    os.mkdir(temp)
    entries: dict[str, str] = {}
    try:
        for rel, source_file, data, digest in members:
            parts = rel.split("/")
            for depth in range(1, len(parts)):
                sub = "/".join(parts[:depth])
                if sub not in entries:
                    os.mkdir(os.path.join(temp, *parts[:depth]))
                    entries[sub] = ""
            info = os.lstat(source_file)
            _write(os.path.join(temp, *parts), data, info)
            entries[rel] = f"sha256:{digest}:{stat.S_IMODE(info.st_mode)}"
        for sub, state in entries.items():
            if not state:
                mode = stat.S_IMODE(os.lstat(os.path.join(temp, *sub.split("/"))).st_mode)
                entries[sub] = f"dir:{mode}"
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        os.rename(temp, destination)
    except BaseException:
        from apm_cli.utils.file_ops import robust_rmtree

        robust_rmtree(temp)
        raise
    written = []
    for rel, _source, data, digest in members:
        target = destination / rel
        write_seam._remember_written(target, data, raw=digest)
        written.append(target)
    state = {
        "dir": dict(sorted(entries.items())),
        "mode": stat.S_IMODE(os.lstat(destination).st_mode),
    }
    write_seam.record_after_write(destination, written=state)
    return written
