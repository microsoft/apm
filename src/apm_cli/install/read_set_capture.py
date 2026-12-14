"""Capture half of the dynamic read set (#5838 L3, AUD C1-C3): split from read_set.py.

While active, a process-wide audit hook and thin wrappers over ``os.stat``,
``os.lstat``, ``os.access`` and ``os.readlink`` note every path the run opens,
stats (including probes that find nothing), lists or resolves, the current
directory, every write, and every subprocess or socket. A run that wrote,
spawned or connected is not a no-op the read set can prove (C2). On Windows (car D)
the same hook and wrappers run, plus wrappers over the ``os.path`` probes Windows
implements without ``os.stat`` (``nt._path_*``) and ``realpath``.

:mod:`apm_cli.install.read_set` is the public surface: it re-exports this module's
names and owns the snapshot and re-probe half.
"""

from __future__ import annotations

import builtins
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
