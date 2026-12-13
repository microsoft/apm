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
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
import threading
import time
from typing import Any

# File times can trail the clock (coarse kernel clocks; 2 s on FAT).
RACY_GRAIN_NS = 2_000_000_000
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_WRITE_EVENTS = frozenset(
    {
        "os.chflags",
        "os.chown",
        "os.link",
        "os.removexattr",
        "os.rename",
        "os.setxattr",
        "os.symlink",
        "os.truncate",
        "os.utime",
        "shutil.chown",
        "shutil.copyfile",
        "shutil.copymode",
        "shutil.copystat",
        "shutil.copytree",
        "shutil.make_archive",
        "shutil.move",
        "shutil.rmtree",
        "shutil.unpack_archive",
    }
)
_OPAQUE_EVENTS = frozenset(
    {
        "os.exec",
        "os.fork",
        "os.forkpty",
        "os.kill",
        "os.posix_spawn",
        "os.spawn",
        "os.startfile",
        "os.system",
        "pty.spawn",
        "socket.bind",
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendmsg",
        "socket.sendto",
        "subprocess.Popen",
        "urllib.Request",
        # The registry is an input store on Windows: any read or write is a doubt.
        "winreg.ConnectRegistry",
        "winreg.CreateKey",
        "winreg.DeleteKey",
        "winreg.DeleteValue",
        "winreg.EnumKey",
        "winreg.EnumValue",
        "winreg.OpenKey",
        "winreg.QueryInfoKey",
        "winreg.QueryValue",
        "winreg.SetValue",
    }
)
_WINDOWS = os.name == "nt"
# stat.FILE_ATTRIBUTE_REPARSE_POINT: a symlink, junction or other reparse point (C3).
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_READONLY = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0x1)
# os.path probes that Windows answers without os.stat (nt._path_*), and realpath.
_PATH_PROBES = ("exists", "lexists", "isdir", "isfile", "islink", "isjunction", "realpath")


class ReadSet:
    """What one run read, and whether it did anything a read set cannot prove."""

    def __init__(self, ignore: tuple[str, ...] = (), transient: tuple[str, ...] = ()) -> None:
        self.opened: set[str] = set()
        self.probed: set[str] = set()
        self.probed_objects: list[Any] = []
        self.listed: set[str] = set()
        self.cwd = os.getcwd()
        self.started_ns = time.time_ns()
        # Per thread, while shutil.rmtree runs: its fd-relative events belong to that tree.
        self._rmtree = threading.local()
        self.doubts: list[str] = []
        self._ignore = tuple(os.path.normcase(os.path.abspath(path)) for path in ignore)
        # Journal directories a no-op may write through, if it leaves nothing there.
        self._transient = tuple(
            os.path.normcase(os.path.join(os.path.abspath(p), "")) for p in transient
        )
        self.journaled: set[str] = set()
        # Windows: a transient file's bytes before the run's first write to it, so a
        # write that leaves them unchanged (git's empty config) reads as unchanged.
        self.before: dict[str, bytes | None] = {}

    def _path(self, path: Any) -> str | None:
        if isinstance(path, int):
            return None  # an fd: its file was noted when it was opened
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            self.doubt("an unnamed path")
            return None
        absolute = os.path.normpath(os.path.join(self.cwd, text))
        if os.path.normcase(absolute) in self._ignore:
            return None
        return absolute

    def wrote(self, event: str, paths: tuple) -> None:
        """A write event: journal paths are judged at snapshot(); anything else is a doubt."""
        named = [self._path(p) for p in paths if not isinstance(p, int)]
        if not named and all(isinstance(p, int) for p in paths):
            return  # by fd: covered by the open that made the fd
        for path in named:
            if path is None or not self._is_transient(path):
                self.doubt(f"{event} {path}"[:160])
                return
        for path in named:
            if path is not None and _WINDOWS and path not in self.before:
                self.before[path] = _small_bytes(path)
        self.journaled.update(p for p in named if p is not None)

    def in_rmtree(self) -> bool:
        return getattr(self._rmtree, "depth", 0) > 0

    def _is_transient(self, path: str) -> bool:
        path = os.path.normcase(path)
        return any(path.startswith(root) or path == root[:-1] for root in self._transient)

    def changed(self, event: str, args: tuple) -> None:
        """mkdir, remove, rmdir or chmod, judged before it runs: a no-op is a probe."""
        at = 2 if event in ("os.mkdir", "os.chmod") else 1
        path, dir_fd = args[0], args[at] if len(args) > at else None
        if isinstance(path, int):
            return  # by fd: covered by the open that made the fd
        if dir_fd not in (None, -1):
            if not self.in_rmtree():
                self.doubt(f"{event} relative to a directory fd")
            return  # inside shutil.rmtree: judged by the tree's own path
        absolute = self._path(path)
        if absolute is None:
            return
        info = _lstat(absolute)
        if event == "os.mkdir":
            noop = info is not None and stat.S_ISDIR(info.st_mode)
        elif event == "os.chmod" and _WINDOWS:
            # Windows chmod sets only the read-only attribute, from the S_IWRITE bit.
            noop = info is not None and bool(
                getattr(info, "st_file_attributes", 0) & _READONLY
            ) == (not int(args[1]) & stat.S_IWRITE)
        elif event == "os.chmod":
            noop = info is not None and stat.S_IMODE(info.st_mode) == stat.S_IMODE(int(args[1]))
        else:
            noop = info is None
        if noop:
            self.probed.add(absolute)
        else:
            self.wrote(event, (absolute,))

    def doubt(self, reason: str) -> None:
        if len(self.doubts) < 8:
            self.doubts.append(reason)

    def open(self, path: Any, mode: Any, flags: Any) -> None:
        if path is None or isinstance(path, int):
            return
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int) and flags & _WRITE_FLAGS
        )
        if writes:
            absolute = self._path(path)
            if absolute is None or _bytecode_cache(absolute):
                return  # the interpreter caching compiled code: not install state
            self.wrote("open", (absolute,))
        else:
            self.opened.add(_raw(path))

    def probe(self, path: Any) -> None:
        # The hot path: raw text only; normalized once in snapshot().
        if not isinstance(path, int):
            self.probed.add(_raw(path))

    def listing(self, path: Any) -> None:
        if isinstance(path, int):
            if not self.in_rmtree():
                self.doubt("listed a directory by fd")
            return
        self.listed.add(_raw(self.cwd if path is None else path))

    def resolved(self, raw: set[str]) -> set[str]:
        """Absolute, normalized, minus the ignored paths."""
        join, norm, cwd, fold = os.path.join, os.path.normpath, self.cwd, os.path.normcase
        ignore = set(self._ignore)
        paths = {
            path for path in (norm(join(cwd, text)) for text in raw) if fold(path) not in ignore
        }
        return {path for path in paths if path not in PROCESS_FILES}


# CLOSED LIST (AUD E1): the per-process files the full path may read, each with
# the value it carries, which the record binds explicitly. Any other /proc read
# is opaque (E2): a prefix would let /proc/self/cwd/<file> or fd/<n> tunnel a
# real input out of the key.
PROCESS_FILES: dict[str, str] = {
    "/proc/self/status": "umask",
    "/proc/thread-self/status": "umask",
    f"/proc/{os.getpid()}/status": "umask",
}


def _is_link(info: os.stat_result) -> bool:
    """A symlink, or on Windows any reparse point (a junction is a link too, C3)."""
    return stat.S_ISLNK(info.st_mode) or bool(
        _WINDOWS and getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    )


def _raw(path: Any) -> str:
    return path if type(path) is str else os.fsdecode(os.fspath(path))


def _code_roots() -> tuple[str, ...]:
    """The interpreter's own trees: code the build identity binds, keyed by stat only."""
    roots = {sys.prefix, sys.base_prefix, sys.exec_prefix}
    return tuple(
        os.path.normcase(os.path.join(os.path.realpath(root), "")) for root in roots if root
    )


def _bytecode_cache(path: str) -> bool:
    parent = os.path.basename(os.path.dirname(path))
    return parent == "__pycache__" and ".pyc" in os.path.basename(path)


_ACTIVE: list[ReadSet] = []
_LOCK = threading.Lock()
_HOOKED: list[bool] = []
_REAL: dict[str, Any] = {}


_HANDLED = frozenset(
    {"open", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rmdir", "os.chmod"}
    | {"socket.bind", "os.chdir"}
    | _WRITE_EVENTS
    | _OPAQUE_EVENTS
)


def _hook(event: str, args: tuple) -> None:
    # Every audit event of the process passes here: one set lookup for the rest.
    if event not in _HANDLED or not _ACTIVE:
        return
    reads = _ACTIVE[-1]
    if event == "open":
        reads.open(*args[:3])
    elif event in ("os.listdir", "os.scandir"):
        reads.listing(args[0] if args else None)
    elif event in ("os.mkdir", "os.remove", "os.rmdir", "os.chmod"):
        reads.changed(event, args)
    elif event == "socket.bind" and _loopback_probe(args):
        pass  # urllib3's IPv6 capability probe at import: port 0, never connects
    elif event in _WRITE_EVENTS:
        paths = args[:2] if event in ("os.rename", "os.link", "os.symlink") else args[:1]
        reads.wrote(event, paths)
    elif event in _OPAQUE_EVENTS:
        reads.doubt(f"{event} {args[:2]!r}"[:160])
    elif event == "os.chdir":
        reads.doubt("changed directory")


def _loopback_probe(args: tuple) -> bool:
    address = args[1] if len(args) > 1 else None
    return (
        isinstance(address, tuple)
        and len(address) >= 2
        and address[0] in ("::1", "127.0.0.1")
        and address[1] == 0
    )


def _wrap(name: str) -> Any:
    real = getattr(os, name)

    def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _ACTIVE:
            if kwargs and kwargs.get("dir_fd") is not None:
                _ACTIVE[-1].doubt(f"{name} relative to a directory fd")
            elif type(path) is str:
                _ACTIVE[-1].probed.add(path)
            elif not isinstance(path, int):
                _ACTIVE[-1].probed_objects.append(path)  # named once, in snapshot()
        return real(path, *args, **kwargs)

    _REAL[name] = real
    return wrapper


def _wrap_path(name: str) -> Any:
    """An ``os.path`` probe on Windows, noted like ``os.stat`` (it never calls it)."""
    real = getattr(os.path, name)

    def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _ACTIVE:
            _ACTIVE[-1].probe(path)
        return real(path, *args, **kwargs)

    _REAL[f"path.{name}"] = real
    return wrapper


def _rmtree(path: Any, *args: Any, **kwargs: Any) -> Any:
    reads = _ACTIVE[-1] if _ACTIVE else None
    if reads is None:
        return _REAL["rmtree"](path, *args, **kwargs)
    absolute = reads._path(path)
    if absolute is not None and _lstat(absolute) is not None:
        reads.wrote("shutil.rmtree", (absolute,))
    local = reads._rmtree
    local.depth = getattr(local, "depth", 0) + 1
    try:
        return _REAL["rmtree"](path, *args, **kwargs)
    finally:
        local.depth -= 1


def start(ignore: tuple[str, ...] = (), transient: tuple[str, ...] = ()) -> ReadSet | None:
    """Start noting this process's reads; None where the read set is not supported."""
    if os.name not in ("posix", "nt"):
        return None
    reads = ReadSet(ignore, transient)
    with _LOCK:
        if not _HOOKED:
            sys.addaudithook(_hook)
            _HOOKED.append(True)
        for name in ("stat", "lstat", "access", "readlink"):
            if name not in _REAL:
                setattr(os, name, _wrap(name))
        if _WINDOWS:
            for name in _PATH_PROBES:
                if hasattr(os.path, name) and f"path.{name}" not in _REAL:
                    setattr(os.path, name, _wrap_path(name))
        if "rmtree" not in _REAL:
            _REAL["rmtree"] = shutil.rmtree
            shutil.rmtree = _rmtree
        _ACTIVE.append(reads)
    return reads


def stop(reads: ReadSet | None) -> None:
    """Stop noting; restore the wrapped functions."""
    with _LOCK:
        if reads is not None and reads in _ACTIVE:
            _ACTIVE.remove(reads)
        if not _ACTIVE:
            for name, real in _REAL.items():
                if name.startswith("path."):
                    setattr(os.path, name[5:], real)
                else:
                    setattr(shutil if name == "rmtree" else os, name, real)
            _REAL.clear()


def _tuple(info: os.stat_result) -> list[int]:
    return [
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def _racy(info: os.stat_result, issued_ns: int) -> bool:
    return max(info.st_mtime_ns, info.st_ctime_ns) >= issued_ns - RACY_GRAIN_NS


def _lstat(path: str) -> os.stat_result | None:
    try:
        return _REAL.get("lstat", os.lstat)(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


_SMALL = 65536


def _small_bytes(path: str) -> bytes | None:
    """A small regular file's bytes, else None (absent, large, a link or special)."""
    info = _lstat(path)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_size > _SMALL:
        return None
    if getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
        return None
    try:
        with open(path, "rb") as handle:
            return handle.read(_SMALL + 1)
    except OSError:
        return None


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
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError(f"{path} changed while read")
        return hashlib.sha256(handle.read()).hexdigest()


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


def _entries(path: str, strict: bool) -> list[list[str]]:
    """Names and lstat types; a link is listed as one, except inside the strict zone (C3)."""
    rows = []
    with os.scandir(path) as scan:
        for entry in scan:
            if entry.is_symlink() or (
                _WINDOWS and entry.stat(follow_symlinks=False).st_file_attributes & _REPARSE_POINT
            ):
                if strict:
                    raise ValueError(f"{entry.path} is a link")
                rows.append([entry.name, "link"])
                continue
            rows.append([entry.name, "dir" if entry.is_dir(follow_symlinks=False) else "file"])
    return sorted(rows)


def _strict(path: str, roots: tuple[str, ...]) -> bool:
    path = os.path.normcase(path)
    return any(path == root[:-1] or path.startswith(root) for root in roots)


def snapshot(reads: ReadSet, issued_ns: int, strict: tuple[str, ...] = ()) -> dict:
    """The identity of every noted path; ValueError when one cannot be proven (C3).

    Inside the *strict* roots (the requested sources and the APM home) a link
    makes no snapshot. Elsewhere a path the run only probed may be a link (macOS
    ``/var``, a symlinked dotfile): it is keyed by its lstat type and target,
    never followed.
    """
    roots = tuple(os.path.normcase(os.path.join(os.path.abspath(root), "")) for root in strict)
    if reads.doubts:
        raise ValueError(" ; ".join(reads.doubts[:3]))
    kept: set[str] = set()
    for path in sorted(reads.journaled):
        if _lstat(path) is not None:
            before = reads.before.get(path)
            if before is not None and _small_bytes(path) == before:
                kept.add(path)  # rewritten with the bytes it held: a read, keyed below
                continue
            raise ValueError(f"left {path}")  # a journal write that stayed is a change
    reads.probed.update(_raw(path) for path in {id(o): o for o in reads.probed_objects}.values())
    opened, probed, listed = (
        reads.resolved(raw) for raw in (reads.opened, reads.probed, reads.listed)
    )
    for path in opened | probed | listed:
        if path == "/proc" or path.startswith("/proc/"):
            raise ValueError(f"read {path}")  # opaque per-process state (AUD E2)
    opened |= kept
    code = _code_roots()
    paths: dict[str, Any] = {}
    for path in sorted(opened | probed | listed):
        info = _lstat(path)
        is_code = os.path.normcase(path).startswith(code)
        in_strict = _strict(path, roots)
        if info is not None and _is_link(info):
            if path in opened or path in listed or in_strict:
                raise ValueError(f"{path} is a link")
            paths[path] = {"kind": "link", "target": os.readlink(path)}
            continue
        # Code under the interpreter's prefix may be hard-linked (uv's cache); it
        # is bound by the build identity and keyed by its stat tuple.
        kind = _kind(info, path, allow_links=is_code)
        row: dict[str, Any] = {"kind": kind}
        if info is not None:
            row["mode"] = stat.S_IMODE(info.st_mode)
        if kind == "file":
            row["stat"] = _tuple(info)
            # The git-index rule: a file settled before the grain is keyed by its
            # stat tuple alone; only a racy one (changed within the grain before
            # issue) needs its bytes, which a hit re-hashes when its stat moves.
            if path in opened and not is_code and _racy(info, issued_ns):
                row["sha256"] = _digest(path, info)
        if kind == "dir" and path in listed:
            row["entries"] = _entries(path, in_strict)
        paths[path] = row
    return {"cwd": reads.cwd, "paths": paths}


def unchanged(shot: dict, issued_ns: int) -> str:
    """ "" when every path still has its snapshot identity, else the first that differs."""
    if os.getcwd() != shot.get("cwd"):
        return "cwd"
    for path, row in (shot.get("paths") or {}).items():
        info = _lstat(path)
        if row.get("kind") == "link" or (info is not None and _is_link(info)):
            if row.get("kind") != "link" or info is None or not _is_link(info):
                return path
            if os.readlink(path) != row.get("target"):
                return path
            continue
        try:
            kind = _kind(info, path, allow_links=row.get("kind") == "file" and "sha256" not in row)
        except ValueError:
            return path
        if kind != row.get("kind") or (
            info is not None and stat.S_IMODE(info.st_mode) != row.get("mode")
        ):
            return path
        if kind == "file":
            same = _tuple(info) == row.get("stat")
            if "sha256" in row:
                if (not same or _racy(info, issued_ns)) and _digest(path, info) != row["sha256"]:
                    return path
            elif not same:
                return path  # settled at issue: any change moves its stat tuple
        if kind == "dir" and "entries" in row and _entries(path, False) != row["entries"]:
            return path
    return ""
