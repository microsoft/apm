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

import builtins
import hashlib
import io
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
# How far a file time can trail the clock on a device that proved fine-grained
# times (listing_capability: a few coarse kernel ticks).
TICK_LAG_NS = 30_000_000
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
# shutil audit events whose arguments are (src, dst): only dst is written.
_COPY_EVENTS = frozenset(
    {"shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree"}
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
# Of those, the ones that follow links, with the type a True answer proves (C1).
_PATH_FOLLOWED: dict[str, int | None] = {
    "exists": None,
    "isdir": stat.S_IFDIR,
    "isfile": stat.S_IFREG,
}


class ReadSet:
    """What one run read, and whether it did anything a read set cannot prove."""

    def __init__(
        self,
        ignore: tuple[str, ...] = (),
        transient: tuple[str, ...] = (),
        scratch: tuple[str, ...] = (),
    ) -> None:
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
        self._ignore = tuple(os.path.normcase(os.path.abspath(path)) for path in ignore)
        # Journal directories a no-op may write through, if it leaves nothing there.
        self._transient = tuple(
            os.path.normcase(os.path.join(os.path.abspath(p), "")) for p in transient
        )
        # Directories (the system temp dir) where the run may create its OWN scratch: a
        # path it creates directly there becomes transient; their other entries, which
        # may be declared inputs, are judged like any other path (#6053 H2).
        self._scratch = frozenset(os.path.normcase(os.path.abspath(p)) for p in scratch)
        self._own: set[str] = set()
        self.journaled: set[str] = set()
        # Windows: a transient file's bytes before the run's first write to it, so a
        # write that leaves them unchanged (git's empty config) reads as unchanged.
        self.before: dict[str, bytes | None] = {}
        # Paths a no-op chmod touched (their ctime moves with no change).
        self.chmodded: set[str] = set()
        self.parents_written: set[str] = set()
        # Paths a probe found absent (AUD W1): one that exists at the snapshot was
        # created during the run.
        self.absent: set[str] = set()
        # Windows: per st_dev, whether the volume is a fixed NTFS/ReFS one (tick times).
        self.tick_volumes: dict[int, bool] = {}
        # Paths a probe, open or listing found PRESENT (#5838 record v3, Tb-1): one that
        # is gone at the snapshot was deleted during the run, whatever was noted before.
        self.seen_present: set[str] = set()
        self.seen_objects: list[Any] = []
        # Of those, the ones a probe FOLLOWED through links (stat, access): their final
        # target existed then, so it must still exist at the snapshot (C1).
        # path -> the file type (S_IFMT) the probe saw at the end of the chain, or None
        # when it only learnt presence (access).
        self.followed: dict[str, int | None] = {}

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
        if named and all(p is not None and _bytecode_cache(p) for p in named):
            return  # the interpreter caching compiled code: not install state
        if not named and all(isinstance(p, int) for p in paths):
            return  # by fd: covered by the open that made the fd
        for path in named:
            if path is None or not (self._is_transient(path) or self._own_scratch(path)):
                self.doubt(f"{event} {path}"[:160])
                return
        for path in named:
            if path is not None and _WINDOWS and path not in self.before:
                self.before[path] = _small_bytes(path)
        self.journaled.update(p for p in named if p is not None)

    def _own_scratch(self, path: str) -> bool:
        """*path* is new, directly in a scratch directory: the run's own (#6053 H2)."""
        if os.path.normcase(os.path.dirname(path)) not in self._scratch:
            return False
        if _lstat(path) is not None:
            return False
        self._own.add(os.path.normcase(path))
        return True

    def in_rmtree(self) -> bool:
        return getattr(self._rmtree, "depth", 0) > 0

    def _is_transient(self, path: str) -> bool:
        path = os.path.normcase(path)
        if path in self._own or any(path.startswith(own + os.sep) for own in self._own):
            return True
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
            if event == "os.chmod":
                self.chmodded.add(absolute)
            elif event in ("os.remove", "os.rmdir"):
                self.absent.add(absolute)
        else:
            self.wrote(event, (absolute,))

    def saw(self, path: Any, followed: bool = False, kind: int | None = None) -> None:
        if type(path) is str:
            self.seen_present.add(path)
            if followed:
                self._typed(path, kind)
        elif path is not None and type(path) is not int:
            self.seen_objects.append(path)  # named once, in snapshot()
            if followed:
                self._typed(_raw(path), kind)

    def _typed(self, key: str, kind: int | None) -> None:
        # AUD R1: a presence-only probe (no type) never erases a type already seen.
        if kind is not None or key not in self.followed:
            self.followed[key] = kind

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
# The active read set's probe recorders, read by the stat wrappers (None: inactive).
_ADD: Any = None
_APPEND: Any = None
_SEEN: Any = None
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
    elif event in _COPY_EVENTS:
        # (src, dst): the copy reads src (its bytes and listings are noted by their own
        # open and scandir events) and writes only dst (#6053).
        if args:
            reads.probe(args[0])
        reads.wrote(event, args[1:2])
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
        try:
            result = real(path, *args, **kwargs)
        except (FileNotFoundError, NotADirectoryError):
            _note_absent(path)
            raise
        if result is False:
            if _ACTIVE and _lstat(_raw(path)) is None:
                _note_absent(path)  # os.access answers absence without raising (#6053 H3)
        elif _SEEN is not None and not kwargs.get("dir_fd"):
            # Tb-1: success only (access: True, following links unless told not to).
            _SEEN(path, name == "access" and kwargs.get("follow_symlinks", True))
        return result

    _REAL[name] = real
    return wrapper


def _wrap_path(name: str) -> Any:
    """An ``os.path`` probe on Windows, noted like ``os.stat`` (it never calls it)."""
    real = getattr(os.path, name)

    def wrapper(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _ACTIVE:
            _ACTIVE[-1].probe(path)
        result = real(path, *args, **kwargs)
        if name == "realpath":
            return result
        if result:
            if _SEEN is not None:  # Tb-1 and C1, as _wrap_stat notes them
                _SEEN(path, name in _PATH_FOLLOWED, _PATH_FOLLOWED.get(name))
            return result
        info = None if name in ("exists", "lexists") else _lstat(_raw(path))
        if info is None:
            _note_absent(path)  # AUD W1/#6053 H3: nt._path_* answer absence without raising
        elif _SEEN is not None and not _is_link(info):
            # Present, of another type than asked: the type os.stat would have noted (C1).
            _SEEN(path, name in _PATH_FOLLOWED, stat.S_IFMT(info.st_mode))
        elif _SEEN is not None:
            _SEEN(path)  # a link: its chain is keyed whole at the snapshot
        return result

    _REAL[f"path.{name}"] = real
    return wrapper


def _wrap_absence(key: str, real: Any) -> Any:
    """An open or a listing: its audit event notes the path; a failure for absence
    (ENOENT, ENOTDIR) is noted too, so the snapshot can tell a path that was never
    there from one deleted after the read (#6053 H1)."""

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        # The open audit event carries no dir_fd: a path relative to a directory fd
        # would be keyed as cwd/name, so such a call is a doubt (AUD residual).
        if _ADD is not None and kwargs.get("dir_fd") is not None:
            _ACTIVE[-1].doubt(f"{key} relative to a directory fd")
        try:
            result = real(*args, **kwargs)
        except (FileNotFoundError, NotADirectoryError):
            if _ACTIVE:
                path = args[0] if args else kwargs.get("file", kwargs.get("path", "."))
                _note_absent(path)
            raise
        if _SEEN is not None and not kwargs.get("dir_fd"):
            _SEEN(args[0] if args else kwargs.get("file", kwargs.get("path", ".")))
        return result

    _REAL[key] = real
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
        try:
            if name == "lstat":
                result = real(path, dir_fd=dir_fd)
            else:
                result = real(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        except (FileNotFoundError, NotADirectoryError):
            _note_absent(path)
            raise
        if _SEEN is not None and dir_fd is None:
            # Tb-1: success only; a followed stat also keeps the type it saw (C1).
            _SEEN(path, name == "stat" and follow_symlinks, stat.S_IFMT(result.st_mode))
        return result

    return wrapper


# Capability sets callers test by identity (``os.open in os.supports_dir_fd``),
# some once at import: a wrapper joins each set its real function is in.
_CAPABILITIES = ("supports_dir_fd", "supports_fd", "supports_follow_symlinks")


def _install_os(name: str, wrapper: Any) -> None:
    real = getattr(os, name)
    for attr in _CAPABILITIES:
        members = getattr(os, attr, None)
        if members is not None and real in members:
            members.add(wrapper)
    setattr(os, name, wrapper)


def _restore_os(name: str, real: Any) -> None:
    wrapper = getattr(os, name)
    setattr(os, name, real)
    if wrapper is not real:
        for attr in _CAPABILITIES:
            getattr(os, attr, set()).discard(wrapper)


def _note_absent(path: Any) -> None:
    """A probe found *path* absent (AUD W1); the exception path only, so free on a hit."""
    if _ACTIVE and type(path) is not int:
        _ACTIVE[-1].absent.add(_raw(path))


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


def start(
    ignore: tuple[str, ...] = (), transient: tuple[str, ...] = (), scratch: tuple[str, ...] = ()
) -> ReadSet | None:
    """Start noting this process's reads; None where the read set is not supported."""
    if os.name not in ("posix", "nt"):
        return None
    reads = ReadSet(ignore, transient, scratch)
    with _LOCK:
        if not _HOOKED:
            sys.addaudithook(_hook)
            _HOOKED.append(True)
        for name in ("stat", "lstat", "access", "readlink"):
            if name not in _REAL:
                _install_os(name, _wrap(name))
        if _WINDOWS:
            for name in _PATH_PROBES:
                if hasattr(os.path, name) and f"path.{name}" not in _REAL:
                    setattr(os.path, name, _wrap_path(name))
        if "rmtree" not in _REAL:
            _REAL["rmtree"] = shutil.rmtree
            shutil.rmtree = _rmtree
        if "io.open" not in _REAL:
            builtins.open = io.open = _wrap_absence("io.open", io.open)  # one object
        for name in ("open", "listdir", "scandir"):
            if f"os.{name}" not in _REAL:
                _install_os(name, _wrap_absence(f"os.{name}", getattr(os, name)))
        _ACTIVE.append(reads)
        _bind(reads)
    return reads


def _bind(reads: ReadSet | None) -> None:
    global _ADD, _APPEND, _SEEN
    _ADD = None if reads is None else reads.probed.add
    _APPEND = None if reads is None else reads.probed_objects.append
    _SEEN = None if reads is None else reads.saw


def stop(reads: ReadSet | None) -> None:
    """Stop noting; restore the wrapped functions."""
    with _LOCK:
        if reads is not None and reads in _ACTIVE:
            _ACTIVE.remove(reads)
        _bind(_ACTIVE[-1] if _ACTIVE else None)
        if not _ACTIVE:
            for name, real in _REAL.items():
                if name.startswith("path."):
                    setattr(os.path, name[5:], real)
                elif name == "io.open":
                    builtins.open = io.open = real
                elif name.startswith("os."):
                    _restore_os(name[3:], real)
                elif name == "rmtree":
                    shutil.rmtree = real
                else:
                    _restore_os(name, real)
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
    for path in sorted(reads.chmodded & (opened | listed)):
        # AUD (b): a no-op chmod moves ctime, so its settle check is mtime only; a read
        # or listed path must keep both, or a change that restores mtime would hide.
        raise ValueError(f"{path}: its mode was set during the run and it was read")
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
