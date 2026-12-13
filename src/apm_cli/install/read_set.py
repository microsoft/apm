"""The dynamic read set of one CLI run, captured at the I/O boundary (#5838 L3, AUD C1-C3).

While active, a process-wide audit hook and thin wrappers over ``os.stat``,
``os.lstat``, ``os.access``, ``os.readlink`` and ``os.open`` note every path the run opens,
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

POSIX only: on Windows nothing is captured and nothing is recorded.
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

from apm_cli.install.static_notices import socket_probe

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
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendmsg",
        "socket.sendto",
        "subprocess.Popen",
        "urllib.Request",
    }
)


class ReadSet:
    """What one run read, and whether it did anything a read set cannot prove."""

    def __init__(self, ignore: tuple[str, ...] = (), transient: tuple[str, ...] = ()) -> None:
        self.opened: set[str] = set()
        self.probed: set[str] = set()
        self.probed_objects: list[Any] = []
        self.sockets = 0
        self.probe_binds = 0
        self.listed: set[str] = set()
        self.cwd = os.getcwd()
        self.started_ns = time.time_ns()
        # Per thread, while shutil.rmtree runs: its fd-relative events belong to that tree.
        self._rmtree = threading.local()
        self.doubts: list[str] = []
        self._ignore = tuple(os.path.abspath(path) for path in ignore)
        # Journal directories a no-op may write through, if it leaves nothing there.
        self._transient = tuple(os.path.join(os.path.abspath(p), "") for p in transient)
        self.journaled: set[str] = set()

    def _path(self, path: Any) -> str | None:
        if isinstance(path, int):
            return None  # an fd: its file was noted when it was opened
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            self.doubt("an unnamed path")
            return None
        absolute = os.path.normpath(os.path.join(self.cwd, text))
        if absolute in self._ignore:
            return None
        return absolute

    def wrote(self, event: str, paths: tuple) -> None:
        """A write event: journal paths are judged at snapshot(); anything else is a doubt."""
        named = [self._path(p) for p in paths if not isinstance(p, int)]
        if named and all(p is not None and _bytecode_cache(p) for p in named):
            return  # the interpreter caching compiled code: not install state
        if not named and all(isinstance(p, int) for p in paths):
            return  # by fd: covered by the open that made the fd
        for path in named:
            if path is None or not self._is_transient(path):
                self.doubt(f"{event} {path}"[:160])
                return
        self.journaled.update(p for p in named if p is not None)

    def in_rmtree(self) -> bool:
        return getattr(self._rmtree, "depth", 0) > 0

    def _is_transient(self, path: str) -> bool:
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
        join, norm, cwd = os.path.join, os.path.normpath, self.cwd
        paths = {norm(join(cwd, text)) for text in raw} - set(self._ignore)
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


def _raw(path: Any) -> str:
    return path if type(path) is str else os.fsdecode(os.fspath(path))


def _code_roots() -> tuple[str, ...]:
    """The interpreter's own trees: code the build identity binds, keyed by stat only."""
    roots = {sys.prefix, sys.base_prefix, sys.exec_prefix}
    return tuple(os.path.join(os.path.realpath(root), "") for root in roots if root)


def _bytecode_cache(path: str) -> bool:
    parent = os.path.basename(os.path.dirname(path))
    return parent == "__pycache__" and ".pyc" in os.path.basename(path)


_ACTIVE: list[ReadSet] = []
# The active read set's probe recorders, read by the stat wrappers (None: inactive).
_ADD: Any = None
_APPEND: Any = None
_LOCK = threading.Lock()
_HOOKED: list[bool] = []
_REAL: dict[str, Any] = {}


_HANDLED = frozenset(
    {"open", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rmdir", "os.chmod"}
    | {"socket.__new__", "socket.bind", "os.chdir"}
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
    elif event == "socket.__new__":
        reads.sockets += 1
    elif event == "socket.bind":
        sock = args[0] if args else None
        if socket_probe(getattr(sock, "family", -1), args[1] if len(args) > 1 else None):
            reads.probe_binds += 1
        else:
            reads.doubt(f"socket.bind {args[1:2]!r}"[:160])
    elif event in _WRITE_EVENTS:
        paths = args[:2] if event in ("os.rename", "os.link", "os.symlink") else args[:1]
        reads.wrote(event, paths)
    elif event in _OPAQUE_EVENTS:
        reads.doubt(f"{event} {args[:2]!r}"[:160])
    elif event == "os.chdir":
        reads.doubt("changed directory")


def _wrap(name: str) -> Any:
    real = getattr(os, name)
    if name in ("stat", "lstat"):
        _REAL[name] = real
        return _wrap_stat(name, real)
    if name == "open":
        _REAL[name] = real
        return _wrap_open(real)

    def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
        # The hottest path of a recording run (tens of thousands of calls): one global
        # read when inactive; a bound method call when active.
        if _ADD is not None:
            if kwargs and kwargs.get("dir_fd") is not None:
                _ACTIVE[-1].doubt(f"{name} relative to a directory fd")
            elif type(path) is str:
                _ADD(path)
            elif type(path) is not int:
                _APPEND(path)  # named once, in snapshot()
        return real(path, *args, **kwargs)

    _REAL[name] = real
    return wrapper


def _wrap_stat(name: str, real: Any) -> Any:
    """``os.stat``/``os.lstat`` without argument packing: the hottest call of a run."""

    def wrapper(path: Any, *, dir_fd: Any = None, follow_symlinks: bool = True) -> Any:
        if _ADD is not None:
            if dir_fd is not None:
                _ACTIVE[-1].doubt(f"{name} relative to a directory fd")
            elif type(path) is str:
                _ADD(path)
            elif type(path) is not int:
                _APPEND(path)  # named once, in snapshot()
        if name == "lstat":
            return real(path, dir_fd=dir_fd)
        return real(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    return wrapper


def _wrap_open(real: Any) -> Any:
    """``os.open``: its audit event carries no dir_fd, so a dir_fd open is a doubt (AUD)."""

    def wrapper(path: Any, flags: int, mode: int = 0o777, *, dir_fd: Any = None) -> Any:
        if dir_fd is not None and _ADD is not None:
            _ACTIVE[-1].doubt("open relative to a directory fd")
        return real(path, flags, mode, dir_fd=dir_fd)

    return wrapper


# Capability sets callers test by identity (``os.open in os.supports_dir_fd``),
# some once at import: a wrapper joins each set its real function is in.
_CAPABILITIES = ("supports_dir_fd", "supports_fd", "supports_follow_symlinks")


def _install(name: str) -> None:
    real = getattr(os, name)
    wrapper = _wrap(name)
    for attr in _CAPABILITIES:
        members = getattr(os, attr, None)
        if members is not None and real in members:
            members.add(wrapper)
    setattr(os, name, wrapper)


def _restore(name: str, real: Any) -> None:
    wrapper = getattr(os, name)
    setattr(os, name, real)
    if wrapper is not real:
        for attr in _CAPABILITIES:
            getattr(os, attr, set()).discard(wrapper)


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
    if os.name != "posix":
        return None
    reads = ReadSet(ignore, transient)
    with _LOCK:
        if not _HOOKED:
            sys.addaudithook(_hook)
            _HOOKED.append(True)
        for name in ("stat", "lstat", "access", "readlink", "open"):
            if name not in _REAL:
                _install(name)
        if "rmtree" not in _REAL:
            _REAL["rmtree"] = shutil.rmtree
            shutil.rmtree = _rmtree
        _ACTIVE.append(reads)
        _bind(reads)
    return reads


def _bind(reads: ReadSet | None) -> None:
    global _ADD, _APPEND
    _ADD = None if reads is None else reads.probed.add
    _APPEND = None if reads is None else reads.probed_objects.append


def stop(reads: ReadSet | None) -> None:
    """Stop noting; restore the wrapped functions."""
    with _LOCK:
        if reads is not None and reads in _ACTIVE:
            _ACTIVE.remove(reads)
        _bind(_ACTIVE[-1] if _ACTIVE else None)
        if not _ACTIVE:
            for name, real in _REAL.items():
                if name == "rmtree":
                    shutil.rmtree = real
                else:
                    _restore(name, real)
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


def _digest(path: str, info: os.stat_result) -> str:
    """sha256 of a regular file, opened no-follow and judged again on the open file."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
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
            if entry.is_symlink():
                if strict:
                    raise ValueError(f"{entry.path} is a link")
                rows.append("l" + entry.name)
            else:
                rows.append(("d" if entry.is_dir(follow_symlinks=False) else "f") + entry.name)
    return "/".join(sorted(rows))


def _strict(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == root[:-1] or path.startswith(root) for root in roots)


def snapshot(
    reads: ReadSet,
    issued_ns: int,
    strict: tuple[str, ...] = (),
    listing_devices: frozenset[int] = frozenset(),
) -> dict:
    """The identity of every noted path; ValueError when one cannot be proven (C3).

    Inside the *strict* roots (the requested sources and the APM home) a link
    makes no snapshot. Elsewhere a path the run only probed may be a link (macOS
    ``/var``, a symlinked dotfile): it is keyed by its lstat type and target,
    never followed.
    """
    roots = tuple(os.path.join(os.path.abspath(root), "") for root in strict)
    if reads.doubts:
        raise ValueError(" ; ".join(reads.doubts[:3]))
    if reads.sockets and (reads.sockets, reads.probe_binds) != (1, 1):
        # Only the one allowlisted probe socket (static_notices.LOOPBACK_PROBES).
        raise ValueError(f"{reads.sockets} socket(s), {reads.probe_binds} probe bind(s)")
    for path in sorted(reads.journaled):
        if _lstat(path) is not None:
            raise ValueError(f"left {path}")  # a journal write that stayed is a change
    reads.probed.update(_raw(path) for path in {id(o): o for o in reads.probed_objects}.values())
    opened, probed, listed = (
        reads.resolved(raw) for raw in (reads.opened, reads.probed, reads.listed)
    )
    for path in opened | probed | listed:
        if path == "/proc" or path.startswith("/proc/"):
            raise ValueError(f"read {path}")  # opaque per-process state (AUD E2)
    code = _code_roots()
    paths: dict[str, Any] = {}
    code_paths: list[str] = []
    for path in sorted(opened | probed | listed):
        info = _lstat(path)
        is_code = path.startswith(code)
        if is_code and (info is None or not stat.S_ISLNK(info.st_mode)):
            # Interpreter code (and the import system's listings of its directories)
            # is bound by the build identity: one lstat digest for all, never re-listed;
            # a directory's mtime/ctime move with any entry added or removed.
            code_paths.append(path)
            continue
        in_strict = _strict(path, roots)
        if info is not None and stat.S_ISLNK(info.st_mode):
            if path in opened or path in listed or in_strict:
                raise ValueError(f"{path} is a link")
            _key_chain(path, paths, roots)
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
            # A directory's mtime/ctime move with any entry created, deleted or
            # renamed (POSIX): its stat tuple keys the listing. Only a racy one
            # (changed within the grain before issue) records its entries too.
            row["stat"] = _tuple(info)
            # AUD D3-D5: only a device that proved its directory times move, and
            # never the strict zone or a racy directory, keys a listing by stat.
            if in_strict or info.st_dev not in listing_devices or _racy(info, issued_ns):
                row["entries"] = _entries(path, in_strict)
        paths[path] = row
    return {
        "cwd": reads.cwd,
        "paths": paths,
        "code": code_paths,
        "code_stat": _code_stat(code_paths),
    }


def _key_chain(path: str, paths: dict[str, Any], roots: tuple[str, ...]) -> None:
    """Key every hop of a probed-only link chain (AUD: lstat type and readlink text);
    a hop inside the strict zone, or a chain longer than 40, makes no snapshot."""
    hop = path
    for _ in range(40):
        info = _lstat(hop)
        if info is None or not stat.S_ISLNK(info.st_mode):
            if hop not in paths:
                kind = _kind(info, hop)
                row: dict[str, Any] = {"kind": kind}
                if info is not None:
                    row["mode"] = stat.S_IMODE(info.st_mode)
                if kind == "file":
                    row["stat"] = _tuple(info)
                paths[hop] = row
            return
        if hop != path and _strict(hop, roots):
            raise ValueError(f"{hop} is a link")
        target = os.readlink(hop)
        paths[hop] = {"kind": "link", "link_to": target}
        hop = os.path.normpath(os.path.join(os.path.dirname(hop), target))
    raise ValueError(f"{path}: link chain too long")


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
    if row.get("kind") == "link" or (info is not None and stat.S_ISLNK(info.st_mode)):
        linked = row.get("kind") == "link" and info is not None and stat.S_ISLNK(info.st_mode)
        return not linked or os.readlink(path) != row.get("link_to")
    try:
        kind = _kind(info, path, allow_links=row.get("kind") == "file" and "sha256" not in row)
    except ValueError:
        return True
    if kind != row.get("kind") or (
        info is not None and stat.S_IMODE(info.st_mode) != row.get("mode")
    ):
        return True
    if kind == "file":
        same = _tuple(info) == row.get("stat")
        if "sha256" not in row:
            return not same  # settled at issue: any change moves its stat tuple
        return (not same or _racy(info, issued_ns)) and _digest(path, info) != row["sha256"]
    if kind != "dir" or "stat" not in row:
        return False
    if "entries" in row:
        same = _tuple(info) == row["stat"]
        return (not same or _racy(info, issued_ns)) and _entries(path, False) != row["entries"]
    return _tuple(info) != row["stat"]  # settled listing: any entry change moves it
