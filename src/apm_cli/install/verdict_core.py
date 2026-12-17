"""The verified-state records' primitives: one owner for how a record reads, digests
and attributes its inputs (split out of ``install/verdict_record.py``, #5838 L3).

No-follow reads judged by fstat, the length-prefixed HMAC over tagged inputs, the
sorted no-follow tree walk, the output tee, and the running build's identity. Every
verified-state record (the project no-op record and the user-scope local re-pass
record) routes through these; none re-derives them.

Imports stay light on purpose: a record hit runs before the CLI is imported.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import os
import stat
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def read_nofollow(path: Path | str) -> bytes | None:
    """Bytes of a regular file opened no-follow, non-blocking, judged by fstat; None if absent."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"not a regular file: {path}")
        if os.name == "nt" and os.path.islink(path):
            raise OSError(f"linked file: {path}")
        return handle.read()


class Digest:
    """Length-prefixed HMAC over tagged inputs (QL C7).

    *tagged* also keeps a keyed per-input digest of each input, which only names
    the changed input of a miss: a record writer keeps them, a replay does not, and
    a replay whose MAC mismatches keys its inputs once more, tagged, to name one
    (#6824 follow-up, QL). The MAC is the same either way. An input that changes
    between the two passes can make the reason name another input; the verdict, a
    miss, is unaffected.
    """

    def __init__(self, key: bytes, *, tagged: bool = True) -> None:
        self._key = key
        self._mac = hmac.new(key, digestmod=hashlib.sha256)
        self._tagged = tagged
        self.tags: list[tuple[str, str]] = []

    def put(self, tag: str, data: bytes) -> None:
        encoded = tag.encode("utf-8", "surrogateescape")
        self._mac.update(len(encoded).to_bytes(4, "little") + encoded)
        self._mac.update(len(data).to_bytes(8, "little") + data)
        if self._tagged:
            # Keyed per-input digests (diagnostics only): a secret value never leaves unkeyed.
            self.tags.append((tag, hmac.new(self._key, data, hashlib.sha256).hexdigest()[:16]))

    def file(self, tag: str, path: Path | str) -> None:
        data = read_nofollow(path)
        self.put(tag, b"\x00absent" if data is None else b"\x01" + data)

    def hexdigest(self) -> str:
        return self._mac.hexdigest()


def tree(
    base: str, skip: tuple[str, ...] = ()
) -> Iterator[tuple[str, list[os.DirEntry[str]], list[str]]]:
    """Pre-order walk in sorted order: (rel dir, non-directory entries, subdir names).

    Directory entries carry their type, so no file is stat'ed twice; a symlink
    (to a file or a directory) is a non-directory entry and is never followed.
    """
    stack = [("", base)]
    while stack:
        rel, path = stack.pop()
        try:
            with os.scandir(path) as scan:
                entries = sorted(scan, key=lambda entry: entry.name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        files = [entry for entry in entries if not entry.is_dir(follow_symlinks=False)]
        dirs = [e.name for e in entries if e.is_dir(follow_symlinks=False) and e.name not in skip]
        yield rel, files, dirs
        for name in reversed(dirs):
            stack.append((f"{rel}/{name}" if rel else name, os.path.join(path, name)))


def walk_files(base: Path, skip: tuple[str, ...] = ()) -> Iterator[Path]:
    for _rel, files, _dirs in tree(str(base), skip):
        for entry in files:
            yield Path(entry.path)


_IDENTITY_LOCK = threading.Lock()  # the resolve pool waits for one tree walk


def build_identity() -> bytes:
    """:func:`compute_build_identity`, computed once per process (#5838)."""
    frozen = getattr(sys, "frozen", False)
    with _IDENTITY_LOCK:
        return _identity_of(sys.executable if frozen else sys.modules["apm_cli"].__file__ or "")


_identity_of = functools.cache(lambda _key: compute_build_identity())  # key -> identity
reset_build_identity = _identity_of.cache_clear  # for tests that edit the APM tree in-process


def compute_build_identity() -> bytes:
    """The running APM implementation (W3d A3): changes with any APM code change.

    A frozen binary's own stat; an installed (non-editable) distribution's RECORD,
    which holds every installed file's hash; otherwise (an editable install or a
    source tree) the content of every file of the package. Never the version alone:
    when none can be read, this raises and neither a record nor a replay proceeds.
    """
    if getattr(sys, "frozen", False):
        # AUD B2: the executable's stat AND the bundle's build manifest (B1), so a
        # replaced contents directory misses; no manifest raises (no record, no hit).
        path = os.path.realpath(sys.executable)
        info = os.stat(path)
        manifest = _frozen_manifest()
        stamp = f"{path}|{info.st_size}|{info.st_mtime_ns}|{info.st_ctime_ns}"
        digest = hashlib.sha256(stamp.encode("utf-8", "surrogateescape") + b"\x00" + manifest)
        return f"frozen|{digest.hexdigest()}".encode()
    package = os.path.dirname(os.path.realpath(sys.modules["apm_cli"].__file__ or ""))
    record = installed_record(package)
    if record is not None:
        return b"installed|" + hashlib.sha256(record).hexdigest().encode()
    digest = hashlib.sha256()

    def refuse(error: OSError) -> None:
        raise error

    for here, dirs, files in os.walk(package, onerror=refuse):
        dirs[:] = sorted(name for name in dirs if name != "__pycache__")
        for name in sorted(files):
            data = read_nofollow(os.path.join(here, name))
            if data is None:
                raise ValueError("the APM source tree cannot be read")
            rel = os.path.relpath(os.path.join(here, name), package)
            digest.update(f"{rel}\x00{len(data)}\x00".encode("utf-8", "surrogateescape"))
            digest.update(data)
    return f"source|{package}|{digest.hexdigest()}".encode("utf-8", "surrogateescape")


# The frozen bundle's build manifest, written by build/apm.spec into its contents
# directory (sys._MEIPASS); its bytes are opaque here.
FROZEN_MANIFEST = "apm-build-manifest.json"


def _frozen_manifest() -> bytes:
    """The running bundle's manifest bytes; OSError when absent, unreadable or empty."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        raise FileNotFoundError(FROZEN_MANIFEST)
    data = read_nofollow(os.path.join(base, FROZEN_MANIFEST))
    if not data:
        raise OSError(f"no readable {FROZEN_MANIFEST}")
    return data


def installed_record(package: str) -> bytes | None:
    """The RECORD of the non-editable distribution that installed *package*, if any."""
    site = os.path.dirname(package)
    try:
        names = [
            n for n in os.listdir(site) if n.startswith("apm_cli-") and n.endswith(".dist-info")
        ]
    except OSError:
        return None
    if len(names) != 1:
        return None
    dist = os.path.join(site, names[0])
    direct = read_nofollow(os.path.join(dist, "direct_url.json")) or b""
    record = read_nofollow(os.path.join(dist, "RECORD"))
    if b'"editable":true' in direct.replace(b" ", b"") or record is None:
        return None  # an editable install's files are the source tree: stat them
    return record if b"apm_cli/__init__.py," in record else None


class Tee:
    """The shown stream, plus what was shown: a verified no-op's exact output."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.parts: list[str] = []

    def write(self, text: str | bytes) -> int:
        # Click probes a stream with write(b"") before a prompt (#6802): what is
        # shown is text, so bytes are recorded decoded and an empty probe not at all.
        if isinstance(text, (bytes, bytearray)):
            if text:
                self.parts.append(bytes(text).decode("utf-8", errors="replace"))
        else:
            self.parts.append(text)
        return self.stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)
