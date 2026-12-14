"""The dynamic read set of one CLI run, captured at the I/O boundary (#5838 L3, AUD C1-C3).

While active, a process-wide audit hook and thin wrappers over ``os.stat``,
``os.lstat``, ``os.access`` and ``os.readlink`` note every path the run opens,
stats (including probes that find nothing), lists or resolves, the current
directory, every write, and every subprocess or socket. A run that wrote,
spawned or connected is not a no-op the read set can prove (C2).

:func:`snapshot` turns the noted set into its identity: lstat type, mode and
stat tuple for every path, sha256 of every opened file, and names with entry
types for every listed directory. Links, special files and multiply linked
files make no snapshot (C3). :func:`unchanged` re-probes a snapshot with the
git-index rule: one lstat per path, and a re-hash only for an opened file whose
stat tuple changed or is racy (modified within the file-time grain before the
snapshot was taken).

On Windows (car D) the same hook and wrappers run, plus wrappers over the
``os.path`` probes Windows implements without ``os.stat`` (``nt._path_*``) and
``realpath``; a reparse point anywhere in the set (a link or a junction) makes no
snapshot, registry reads are doubts, and ignore/transient/code roots compare
case-folded.

The capture half (hook, wrappers, start/stop) lives in
:mod:`apm_cli.install.read_set_capture`; this module re-exports it and owns the
snapshot and re-probe half.
"""

from __future__ import annotations

import hashlib
import os
import stat
from typing import Any

from apm_cli.install.read_set_capture import (  # noqa: F401  (re-exported: the module's public surface)
    _ACTIVE,
    _REPARSE_POINT,
    _WINDOWS,
    PROCESS_FILES,
    RACY_GRAIN_NS,
    TICK_LAG_NS,
    ReadSet,
    _bind,
    _bytecode_cache,
    _code_roots,
    _is_link,
    _lstat,
    _raw,
    _small_bytes,
    _wrap_path,
    start,
    stop,
)


def _tuple(info: os.stat_result) -> list[int]:
    return [
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def _ident(info: os.stat_result) -> list[int]:
    """A probed entry's identity: device, inode and owner, never its times or size.

    A probe-only directory (HOME, ~/.config under the named probes) or a link hop
    is keyed by what the full pipeline reads of it: its root identity binds the
    deployment receipts (device, inode) and its owner gates the user-link policy
    (uid), while its churn-sensitive times and size stay out of the key.
    """
    return [info.st_dev, info.st_ino, info.st_uid]


def _racy(info: os.stat_result, issued_ns: int) -> bool:
    return max(info.st_mtime_ns, info.st_ctime_ns) >= issued_ns - RACY_GRAIN_NS


def _digest(path: str, info: os.stat_result) -> str:
    """sha256 of a regular file, opened no-follow and judged again on the open file."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        if _tuple(os.fstat(handle.fileno())) != _tuple(info):
            raise ValueError(f"{path} changed while read")
        digest = hashlib.sha256(handle.read()).hexdigest()
        if _tuple(os.fstat(handle.fileno())) != _tuple(info):  # written while hashed
            raise ValueError(f"{path} changed while read")
        return digest


def _kind(info: os.stat_result | None, path: str, *, allow_links: bool = False) -> str:
    """'absent', 'dir' or 'file'; ValueError for anything a snapshot cannot prove (C3)."""
    if info is None:
        return "absent"
    if getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
        raise ValueError(f"{path} is a reparse point")
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file or directory")
    if info.st_nlink > 1 and not allow_links:
        raise ValueError(f"{path} is multiply linked")
    return "file"


def _entries(path: str, strict: bool) -> str:
    """Names with their lstat type (``d``, ``f`` or ``l``), ``/``-joined (no name holds
    ``/``); a link is listed as one, except inside the strict zone (C3)."""
    rows = []
    with os.scandir(path) as scan:
        for entry in scan:
            if entry.is_symlink() or (
                _WINDOWS and entry.stat(follow_symlinks=False).st_file_attributes & _REPARSE_POINT
            ):
                if strict:
                    raise ValueError(f"{entry.path} is a link")
                rows.append("l" + entry.name)
            else:
                rows.append(("d" if entry.is_dir(follow_symlinks=False) else "f") + entry.name)
    return "/".join(sorted(rows))


def _strict(path: str, roots: tuple[str, ...]) -> bool:
    path = os.path.normcase(path)
    return any(path == root[:-1] or path.startswith(root) for root in roots)


def snapshot(
    reads: ReadSet,
    issued_ns: int,
    strict: tuple[str, ...] = (),
    listing_devices: frozenset[int] = frozenset(),
    started_ns: int | None = None,
    fs_type: Any = None,
) -> dict:
    """The identity of every noted path; ValueError when one cannot be proven (C3).

    Inside the *strict* roots (the requested sources and the APM home) a link
    makes no snapshot. Elsewhere a path the run only probed may be a link (macOS
    ``/var``, a symlinked dotfile): it is keyed by its lstat type and target,
    never followed.

    With *started_ns* (when the read set started, before any read), a path whose
    mtime or ctime is not older than that, less the device's clock lag, changed
    during the run, possibly after the engine read it: no snapshot (#6053). A
    change after a read always moves ctime past the start.
    """
    roots = tuple(os.path.normcase(os.path.join(os.path.abspath(root), "")) for root in strict)
    if reads.doubts:
        raise ValueError(" ; ".join(reads.doubts[:3]))
    if reads.sockets and (reads.sockets, reads.probe_binds) != (1, 1):
        # Only the one allowlisted probe socket (static_notices.LOOPBACK_PROBES).
        raise ValueError(f"{reads.sockets} socket(s), {reads.probe_binds} probe bind(s)")
    kept: set[str] = set()
    for path in sorted(reads.journaled):
        if _lstat(path) is not None:
            before = reads.before.get(path)
            if before is not None and _small_bytes(path) == before:
                kept.add(path)  # rewritten with the bytes it held: a read, keyed below
                continue
            raise ValueError(f"left {path}")  # a journal write that stayed is a change
    reads.probed.update(_raw(path) for path in {id(o): o for o in reads.probed_objects}.values())
    reads.parents_written = {os.path.dirname(path) for path in reads.journaled}
    opened, probed, listed = (
        reads.resolved(raw) for raw in (reads.opened, reads.probed, reads.listed)
    )
    for path in opened | probed | listed:
        if path == "/proc" or path.startswith("/proc/"):
            raise ValueError(f"read {path}")  # opaque per-process state (AUD E2)
    opened |= kept
    if started_ns is not None:
        _require_still_absent(reads)
    _require_still_present(reads, opened | listed)
    seen = _seen_present(reads)
    followed = _followed(reads, seen)
    network = _network_check(fs_type)
    code = _code_roots()
    paths: dict[str, Any] = {}
    code_paths: list[str] = []
    for path in sorted(opened | probed | listed):
        info = _lstat(path)
        if info is None and path in seen:
            # Tb-2: found present during the run, gone now (the lstat this loop keys by).
            raise ValueError(f"{path} changed during the run (deleted)")
        kind = followed.get(path)
        if kind is not None and info is not None and not _is_link(info):
            if stat.S_IFMT(info.st_mode) != kind:  # C1: not the type the probe saw
                raise ValueError(f"{path} changed during the run (kind)")
        is_code = os.path.normcase(path).startswith(code)
        if started_ns is not None and info is not None and not is_code:
            _require_settled(reads, path, info, started_ns, listing_devices, path in listed)
            if path in opened or path in listed:
                network(path, info)
            if path in opened and _remote_content(info):
                raise ValueError(f"{path} is a cloud or offline file")  # AUD W-C3
        if is_code and (info is None or not stat.S_ISLNK(info.st_mode)):
            # Interpreter code (and the import system's listings of its directories)
            # is bound by the build identity: one lstat digest for all, never re-listed;
            # a directory's mtime/ctime move with any entry added or removed.
            code_paths.append(path)
            continue
        in_strict = _strict(path, roots)
        if info is not None and _is_link(info):
            if path in opened or path in listed or in_strict:
                raise ValueError(f"{path} is a link")
            _key_chain(path, paths, roots, followed=path in followed, kind=followed.get(path))
            continue
        # Code under the interpreter's prefix may be hard-linked (uv's cache); it
        # is bound by the build identity and keyed by its stat tuple.
        kind = _kind(info, path, allow_links=is_code)
        row: dict[str, Any] = {"kind": kind}
        if info is not None:
            row["mode"] = stat.S_IMODE(info.st_mode)
        if kind == "file":
            row["stat"] = _tuple(info)
            if _WINDOWS and not is_code:
                row["change"] = _changed_ns(path, info)  # AUD W-C1
            # The git-index rule: a file settled before the grain is keyed by its
            # stat tuple alone; only a racy one (changed within the grain before
            # issue) needs its bytes, which a hit re-hashes when its stat moves.
            if path in opened and not is_code and _racy(info, issued_ns):
                row["sha256"] = _digest(path, info)
        if info is not None and path not in opened and path not in listed:
            row["id"] = _ident(info)  # probe-only: identity, never times or size
        if kind == "dir" and path in listed:
            # A directory's mtime/ctime move with any entry created, deleted or
            # renamed (POSIX): on a proven device its stat tuple keys the listing.
            row["stat"] = _tuple(info)
            # AUD D3; D5 amended 2026-12-14: the strict zone is still listed here to
            # refuse links (C3), but names are KEPT only where the stat cannot prove
            # the listing (a device that did not prove its directory times move, or
            # racy at issue); a row that keeps them is judged by them at replay.
            unproven = info.st_dev not in listing_devices or _racy(info, issued_ns)
            if in_strict or unproven:
                names = _entries(path, in_strict)
                if unproven:
                    row["entries"] = names
        paths[path] = row
    return {
        "cwd": reads.cwd,
        "paths": paths,
        "code": code_paths,
        "code_stat": _code_stat(code_paths),
    }


def _require_settled(
    reads: ReadSet,
    path: str,
    info: os.stat_result,
    started_ns: int,
    devices: frozenset[int],
    listed: bool,
) -> None:
    """ValueError when *path* changed during the run, possibly after the engine read it.

    A file or a listed directory is judged by its mtime and ctime (ctime alone moves
    on a no-op chmod the run itself made, so only mtime then). A directory the run
    itself wrote scratch into is judged by the journal instead. A directory that was
    only probed is keyed by kind, mode and identity (device, inode, owner), never its
    times, so unrelated entries never matter: it is
    judged by its birth time where the platform reports one (created during the run).
    """
    if reads._is_transient(path) or os.path.basename(path) == "__pycache__":
        return  # scratch the run itself writes through, and interpreter bytecode caches
    lag = (
        TICK_LAG_NS if info.st_dev in devices or _tick_volume(reads, path, info) else RACY_GRAIN_NS
    )
    if stat.S_ISDIR(info.st_mode):
        if path in reads.parents_written:
            if listed:  # AUD W2: its entries may hold a concurrent add beside the scratch
                raise ValueError(f"{path} changed during the run (listed beside scratch)")
            return
        if not listed:
            born = getattr(info, "st_birthtime", None)
            if born is None or int(born * 1e9) < started_ns - lag:
                return
            raise ValueError(f"{path} changed during the run (created)")
    stamps = {"mtime": info.st_mtime_ns}
    if path not in reads.chmodded:
        stamps["ctime"] = _changed_ns(path, info)
    moved = [name for name, ns in stamps.items() if ns >= started_ns - lag]
    if moved:
        raise ValueError(f"{path} changed during the run ({'+'.join(moved)})")


def _tick_volume(reads: ReadSet, path: str, info: os.stat_result) -> bool:
    """Windows: *path* sits on a fixed NTFS/ReFS volume, whose times come from this
    machine's clock at its tick, so a change during the run stamps past the start less
    a tick (no listing probe applies: st_ctime is the creation time). Once per volume."""
    if not _WINDOWS:
        return False
    known = reads.tick_volumes.get(info.st_dev)
    if known is None:
        from apm_cli.install import windows_volume

        known = windows_volume.local_fs_type(path) in windows_volume.LOCAL_FILESYSTEMS
        reads.tick_volumes[info.st_dev] = known
    return known


def _changed_ns(path: str, info: os.stat_result) -> int:
    """When *path*'s metadata last changed: st_ctime on POSIX; on Windows, where
    st_ctime is the creation time, the NTFS ChangeTime (AUD W-C1)."""
    if not _WINDOWS:
        return info.st_ctime_ns
    from apm_cli.install import windows_volume

    changed = windows_volume.change_time_ns(path)
    if changed is None:
        raise ValueError(f"{path}: change time unreadable")
    return changed


def _change_or_none(path: str) -> int | None:
    from apm_cli.install import windows_volume

    return windows_volume.change_time_ns(path)


def _remote_content(info: os.stat_result) -> bool:
    from apm_cli.install import windows_volume

    return windows_volume.remote_content(info)


def _require_still_present(reads: ReadSet, read: set[str]) -> None:
    """ValueError when a path the run opened or listed is gone at the snapshot, unless
    the open or listing itself found it absent (#6053 H1): deleted after the engine
    read it, so the record would key an absence the run never saw."""
    absent = reads.resolved(reads.absent)
    for path in sorted(read - absent):
        if path in reads.journaled or reads._is_transient(path):
            continue  # scratch the run itself writes through
        if _lstat(path) is None:
            raise ValueError(f"{path} changed during the run (deleted)")


def _seen_present(reads: ReadSet) -> set[str]:
    """The paths a probe, open or listing found present (Tb-1), minus the run's own
    scratch and interpreter caches. Each is also opened, probed or listed, so the
    snapshot judges it on the lstat it keys by (Tb-2): one gone at the snapshot was
    deleted during the run, even one an earlier probe found absent."""
    objects = {id(o): o for o in reads.seen_objects}.values()
    seen = reads.resolved(reads.seen_present | {_raw(path) for path in objects})
    return {
        path
        for path in seen
        if path not in reads.journaled
        and not reads._is_transient(path)
        and not _bytecode_cache(path)
    }


def _require_still_absent(reads: ReadSet) -> None:
    """ValueError when a path a probe found absent exists now (AUD W1): created
    during the run, possibly after the engine decided on its absence."""
    for path in sorted(reads.resolved(reads.absent)):
        if reads._is_transient(path) or path.startswith("/proc/"):
            continue  # scratch the run itself writes through
        if _lstat(path) is not None:
            raise ValueError(f"{path} changed during the run (probed absent)")


# AUD W3': the during-run rule trusts file times only on a local filesystem whose
# times come from this machine's clock: a closed allowlist. Any other type (a
# network, VM, container or FUSE share) or an unknown one makes no record.
def _local_filesystems() -> frozenset[str]:
    from apm_cli.install.listing_capability import LISTING_FILESYSTEMS

    return LISTING_FILESYSTEMS | {"overlay", "ext2", "ext3", "f2fs", "hfsplus"}


def _network_check(fs_type: Any, local: frozenset[str] | None = None) -> Any:
    """A per-device check (one statfs per distinct device, cached) that refuses a
    path on a filesystem outside the local allowlist (AUD W3'). On Windows the type
    is the final path's volume, and only NTFS or ReFS on a fixed drive (W-C2)."""
    if _WINDOWS:
        from apm_cli.install import windows_volume

        fs_type = fs_type or windows_volume.local_fs_type
        local = local or windows_volume.LOCAL_FILESYSTEMS
    if fs_type is None:
        from apm_cli.install import listing_capability

        fs_type = listing_capability.fs_type
    local = local or _local_filesystems()
    seen: dict[int, bool] = {}

    def check(path: str, info: os.stat_result) -> None:
        trusted = seen.get(info.st_dev)
        if trusted is None:
            trusted = seen[info.st_dev] = fs_type(path) in local
        if not trusted:
            raise ValueError(f"{path} is not on a local filesystem")

    return check


def _followed(reads: ReadSet, seen: set[str]) -> dict[str, int | None]:
    """Followed probes by resolved path (C1), limited to the seen, non-exempt ones."""
    join, norm, cwd = os.path.join, os.path.normpath, reads.cwd
    out: dict[str, int | None] = {}
    for raw, kind in reads.followed.items():
        path = norm(join(cwd, raw))
        if path in seen:
            out[path] = kind if path not in out else (out[path] or kind)
    return out


def _key_chain(
    path: str,
    paths: dict[str, Any],
    roots: tuple[str, ...],
    *,
    followed: bool = False,
    kind: int | None = None,
) -> None:
    """Key every hop of a probed-only link chain (AUD: lstat type, readlink text and
    the hop's device, inode and owner);
    a hop inside the strict zone, or a chain longer than 40, makes no snapshot.

    C1: when a probe *followed* the chain and found its target, a target gone (or of
    another type) at the snapshot changed during the run. Per hop, a ``..`` in a link
    target out of a parent whose real location differs from its spelling resolves
    through that location, not the spelling, so it is refused."""
    hop = path
    for _ in range(40):
        info = _lstat(hop)
        if followed and hop != path and (info is None or not stat.S_ISLNK(info.st_mode)):
            if info is None:
                raise ValueError(f"{hop} changed during the run (deleted)")
            if kind is not None and stat.S_IFMT(info.st_mode) != kind:
                raise ValueError(f"{hop} changed during the run (kind)")
        if info is None or not stat.S_ISLNK(info.st_mode):
            if hop not in paths:
                kind = _kind(info, hop)
                row: dict[str, Any] = {"kind": kind}
                if info is not None:
                    row["mode"] = stat.S_IMODE(info.st_mode)
                    row["id"] = _ident(info)
                if kind == "file":
                    row["stat"] = _tuple(info)
                paths[hop] = row
            return
        if hop != path and _strict(hop, roots):
            raise ValueError(f"{hop} is a link")
        target = os.readlink(hop)
        if os.pardir in target.replace("\\", "/").split("/"):
            # The kernel resolves each component before a '..'; the chain is keyed by
            # the lexical spelling. Only when both name the same directory is it sound.
            spelled = os.path.join(os.path.dirname(hop), target)
            kernel = os.path.realpath(os.path.dirname(spelled))
            if kernel != os.path.realpath(os.path.dirname(os.path.normpath(spelled))):
                raise ValueError(f"{hop}: a link target climbs with '..' through a link")
            _key_climbed(hop, target, paths)
        paths[hop] = {"kind": "link", "link_to": target, "id": _ident(info)}
        hop = os.path.normpath(os.path.join(os.path.dirname(hop), target))
    raise ValueError(f"{path}: link chain too long")


def _key_climbed(hop: str, target: str, paths: dict[str, Any]) -> None:
    """AUD R2: every directory a '..' in *target* climbs out of (the link's own
    directory included, item 4b) is keyed by its identity; a link (or no directory)
    there makes no snapshot, as a later relink would move where the kernel resolves
    the target."""
    drive, rest = os.path.splitdrive(target)
    here = drive + os.sep if os.path.isabs(target) else os.path.dirname(hop)
    for part in rest.replace("\\", "/").split("/"):
        if part in ("", os.curdir):
            continue
        if part != os.pardir:
            here = os.path.join(here, part)
            continue
        info = _lstat(here)
        if info is None or not stat.S_ISDIR(info.st_mode) or _is_link(info):
            raise ValueError(f"{hop}: a link target climbs with '..' through a link")
        if here not in paths:
            paths[here] = {"kind": "dir", "mode": stat.S_IMODE(info.st_mode), "id": _ident(info)}
        here = os.path.dirname(here)


def _code_stat(paths: list[str]) -> str:
    """One digest over the lstat tuple (or absence) of every interpreter-code path."""
    digest = hashlib.sha256()
    for path in paths:
        info = _lstat(path)
        digest.update(f"{path}\0{_tuple(info) if info is not None else '-'}\0".encode())
    return digest.hexdigest()


def unchanged(shot: dict, issued_ns: int) -> str:
    """ "" when every path still has its snapshot identity, else the first that differs."""
    if os.getcwd() != shot.get("cwd"):
        return "cwd"
    for path, row in (shot.get("paths") or {}).items():
        if _differs(path, row, issued_ns):
            return path
    if _code_stat(list(shot.get("code") or ())) != shot.get("code_stat"):
        return "interpreter code"
    return ""


def _differs(path: str, row: dict, issued_ns: int) -> bool:
    """Whether *path* no longer has the identity *row* recorded (the git-index rule)."""
    info = _lstat(path)
    if row.get("kind") == "link" or (info is not None and _is_link(info)):
        return _link_differs(path, row, info)
    try:
        kind = _kind(info, path, allow_links=row.get("kind") == "file" and "sha256" not in row)
    except ValueError:
        return True
    if (
        kind != row.get("kind")
        or (info is not None and stat.S_IMODE(info.st_mode) != row.get("mode"))
        or _identity_differs(row, info)
    ):
        return True
    if kind == "file":
        return _file_differs(path, row, info, issued_ns)
    if kind != "dir" or "stat" not in row:
        return False
    if "entries" in row:
        # AUD D3; D5 amended 2026-12-14: a row keeps its names only because its stat
        # cannot prove the listing (an unproven device, or racy at issue); they decide.
        return _entries(path, False) != row["entries"]
    return _tuple(info) != row["stat"]  # proven, settled listing: any entry change moves it


def _identity_differs(row: dict, info: os.stat_result | None) -> bool:
    """Whether a probe-only row's device, inode or owner moved (#6088 yi/yw)."""
    return "id" in row and (info is None or _ident(info) != row["id"])


def _link_differs(path: str, row: dict, info: os.stat_result | None) -> bool:
    """A link row: still a link, with the same target text and identity."""
    linked = row.get("kind") == "link" and info is not None and _is_link(info)
    if not linked or os.readlink(path) != row.get("link_to"):
        return True
    return _identity_differs(row, info)


def _file_differs(path: str, row: dict, info: os.stat_result, issued_ns: int) -> bool:
    """A file row: settled ones by stat tuple, racy ones by bytes (the git-index rule)."""
    same = _tuple(info) == row.get("stat")
    if "change" in row:
        same = same and _change_or_none(path) == row["change"]
    if "sha256" not in row:
        return not same  # settled at issue: any change moves its stat tuple
    return (not same or _racy(info, issued_ns)) and _digest(path, info) != row["sha256"]
