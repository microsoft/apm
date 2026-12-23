"""Deterministic SHA-256 content hashing for package integrity verification."""

import codecs
import errno
import hashlib
import os
import stat
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath

from apm_cli.install.cache_pin import MARKER_FILENAME as _APM_PIN_MARKER
from apm_cli.utils.atomic_io import normalize_crlf_to_lf
from apm_cli.utils.path_security import (
    NotRegularFileError,
    PathTraversalError,
    is_link_stat,
    open_regular_file,
)
from apm_cli.utils.paths import relative_to

# Directories excluded from hashing (not relevant to package content)
_EXCLUDED_DIRS = {".git", "__pycache__"}

# Files at the package root excluded from hashing. ``.apm-pin`` is the
# cache-pin marker (see :mod:`apm_cli.install.cache_pin`) written AFTER
# hash recording during install; including it would make the on-disk
# hash diverge from the lockfile-recorded hash on every subsequent
# install, falsely tripping the supply-chain content-hash mismatch
# check. Scoped to root paths only so a package cannot slip a
# ``subdir/.apm-pin`` past the integrity hash.
_EXCLUDED_ROOT_FILES = {_APM_PIN_MARKER}

# Well-known hash for empty/missing packages
_EMPTY_HASH = "sha256:" + hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True)
class PackageDigests:
    """One package tree hashed under both lockfile content-hash streams.

    ``legacy`` is the stream lockfiles at versions 1-3 record; ``framed`` is
    the stream version 4 records. Both come from one read of the same bytes,
    so a lockfile promotion never re-reads a tree it has not verified.
    """

    legacy: str
    framed: str

    def select(self, *, framed: bool) -> str:
        """Return the digest for the stream a lockfile records."""
        return self.framed if framed else self.legacy


def compute_package_digests(
    package_path: Path, *, exclude: Collection[str] = (), legacy: bool = True
) -> PackageDigests:
    """Hash *package_path* once under the framed stream and, unless *legacy* is False, the legacy one.

    The legacy stream feeds each relative path and the file's raw bytes into
    one SHA-256. The framed stream is the encoding the native plugin pin uses
    (:func:`_frame_entry`): NUL-terminated relative path, then the file's own
    SHA-256 digest. Both are platform-invariant only while every file carries
    platform-canonical bytes: git-materialized content already does, and
    every file APM itself writes into the tree MUST be written
    LF-deterministically (``atomic_write_text`` / ``write_text_lf`` /
    ``dump_yaml``). apm#2187/PR #2223 and apm#2619 are the incidents where
    platform-native in-tree writers broke that invariant. Do not normalize
    line endings HERE instead (unlike :func:`compute_file_hash`, apm#1952):
    that would silently change the recorded hash of every package whose
    upstream content legitimately contains CRLF.

    Args:
        package_path: Root directory of the installed package.
        exclude: Package-relative POSIX paths APM itself added after
            materialization (verbatim licence copies, see
            :mod:`apm_cli.deps.carried_license`). An entry ending in ``/`` is
            a whole directory: a nested package's, which its own lock row
            hashes (:mod:`apm_cli.install.nested_packages`). Callers pass them
            from the download result or the lockfile record, never from disk,
            so the hash keeps describing the upstream payload.
    """
    legacy_digest, framed = _hash_package_tree(package_path, exclude, legacy=legacy, framed=True)
    return PackageDigests(legacy_digest, framed)


def _exclusion(exclude: Collection[str]) -> Callable[[str], bool]:
    """Match a relative POSIX path against *exclude*: exact paths, and directories as ``x/``."""
    folders = tuple(entry for entry in exclude if entry.endswith("/"))
    if not folders:
        return exclude.__contains__
    return lambda rel: rel in exclude or rel.startswith(folders)


def _hash_package_tree(
    package_path: Path, exclude: Collection[str], *, legacy: bool, framed: bool
) -> tuple[str, str]:
    """Feed only the requested streams; an unrequested stream returns ``""``."""
    if not package_path.is_dir():
        return (_EMPTY_HASH if legacy else ""), (_EMPTY_HASH if framed else "")
    legacy_hasher = hashlib.sha256() if legacy else None
    framed_hasher = hashlib.sha256() if framed else None
    excluded = _exclusion(exclude)
    for rel_path in _package_files(package_path):
        if exclude and excluded(rel_path.as_posix()):
            continue
        payload = (package_path / rel_path).read_bytes()
        if legacy_hasher is not None:
            legacy_hasher.update(rel_path.as_posix().encode("utf-8"))
            legacy_hasher.update(payload)
        if framed_hasher is not None:
            framed_hasher.update(_frame_entry(rel_path, payload))
    return (
        f"sha256:{legacy_hasher.hexdigest()}" if legacy_hasher else "",
        f"sha256:{framed_hasher.hexdigest()}" if framed_hasher else "",
    )


def _whole_tree_hash(package_path: Path, exclude: Collection[str], *, framed: bool) -> str | None:
    """:func:`compute_package_hash` in one no-follow walk, or None when the hash is blind.

    The hash skips links, junctions, non-regular files and any entry named like
    an excluded directory; a tree holding one (or a directory that cannot be
    listed) returns None, since its hash does not cover what a reader could
    see. Over any other tree the digest equals :func:`compute_package_hash`,
    from one walk that reads each file once (#6338). After the reads, every
    listing is taken again and must match its first form (names, types and
    inodes) under the same unlinked root, so an entry added, removed or
    replaced while the files were read fails, as the walk after hashing did.
    """
    root = os.fspath(package_path)
    identity = _directory_identity(root)
    if identity is None:
        return None
    listings: list[tuple[str, list[tuple[str, bool, int]]]] = []
    files: list[tuple[str, str]] = []
    pending = [("", root)]
    while pending:
        rel, directory = pending.pop()
        listing = _listing(directory)
        if listing is None:
            return None
        listings.append((directory, listing))
        for name, is_dir, _inode in listing:
            child = (f"{rel}/{name}" if rel else name, os.path.join(directory, name))
            (pending if is_dir else files).append(child)
    hasher = hashlib.sha256()
    excluded = _exclusion(exclude)
    for rel, path in sorted(files):
        if excluded(rel) or rel in _EXCLUDED_ROOT_FILES:  # a root file has no "/"
            continue
        with open_regular_file(Path(path)) as handle:
            payload = handle.read()
        if framed:
            hasher.update(_frame_entry(PurePosixPath(rel), payload))
        else:
            hasher.update(rel.encode("utf-8"))
            hasher.update(payload)
    if _directory_identity(root) != identity or any(
        _listing(directory) != listing for directory, listing in listings
    ):
        return None
    return f"sha256:{hasher.hexdigest()}"


def _listing(directory: str) -> list[tuple[str, bool, int]] | None:
    """Each entry's name, whether it is a directory, and its inode, sorted.

    None when an entry is one the package hash skips: a link or junction, a
    non-regular file, or a name of an excluded directory.
    """
    entries: list[tuple[str, bool, int]] = []
    with os.scandir(directory) as scan:
        for entry in scan:
            if entry.name in _EXCLUDED_DIRS or _linked_entry(entry):
                return None
            if entry.is_dir(follow_symlinks=False):
                entries.append((entry.name, True, entry.inode()))
            elif entry.is_file(follow_symlinks=False):
                entries.append((entry.name, False, entry.inode()))
            else:
                return None
    entries.sort()
    return entries


def _linked_entry(entry: os.DirEntry[str]) -> bool:
    """A symlink, or on Windows any name-surrogate reparse point (a junction)."""
    if entry.is_symlink():
        return True
    # Windows scandir carries the reparse data, so this stat costs no system call.
    return os.name == "nt" and is_link_stat(entry.stat(follow_symlinks=False))


def _directory_identity(path: str) -> tuple[int, int] | None:
    """The device and inode of the unlinked directory at *path*; None for anything else."""
    info = os.lstat(path)
    if is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        return None
    return info.st_dev, info.st_ino


def compute_package_hash(
    package_path: Path, *, exclude: Collection[str] = (), framed: bool = True
) -> str:
    """Compute a deterministic SHA-256 hash of a package's file tree.

    The hash covers sorted file paths and their contents, independent of
    filesystem ordering and metadata (timestamps, permissions). *framed*
    selects the stream: lockfile version 4 records the framed stream,
    versions 1-3 the legacy stream (see :func:`compute_package_digests`).
    Callers verifying a lock row pass the row's ``content_hash_framed``.

    Returns:
        Hash string in format ``"sha256:<hex_digest>"``.
    """
    legacy, framed_digest = _hash_package_tree(
        package_path, exclude, legacy=not framed, framed=framed
    )
    return framed_digest if framed else legacy


def _excluded_payload_path(
    rel: PurePath, excluded: Collection[str], skip_roots: tuple[str, ...]
) -> bool:
    """Whether a relative path lies in a directory the payload never covers."""
    return any(part in excluded for part in rel.parts) or rel.parts[0] in skip_roots


def _native_excluded(rel: PurePath, skip_roots: tuple[str, ...]) -> bool:
    """Whether a native plugin path is version-control metadata or under *skip_roots*.

    Reads the one ``.git`` predicate the pre-deploy scan reads, so the copied
    and the scanned native file sets cannot disagree (#6016).
    """
    # Deferred: read-only commands (apm list) import this module on a module budget.
    from apm_cli.security.gate import is_vcs_metadata_name

    return any(is_vcs_metadata_name(part) for part in rel.parts) or rel.parts[0] in skip_roots


def _package_files(
    package_path: Path, *, native: bool = False, skip_roots: tuple[str, ...] = ()
) -> list[Path]:
    """Select canonical payload paths without following publisher symlinks."""
    regular_files: list[Path] = []
    walk_budget = _NATIVE_WALK_BUDGET.get() if native else None
    items = package_path.rglob("*") if walk_budget is None else _entries_as_read(package_path)
    for item in items:
        rel = relative_to(item, package_path)
        if walk_budget is not None:
            _spend_walk(walk_budget, item, rel)
        if (
            _native_excluded(rel, skip_roots)
            if native
            else _excluded_payload_path(rel, _EXCLUDED_DIRS, skip_roots)
        ):
            continue
        if item.is_symlink():
            if native:
                raise PathTraversalError(f"Native bundle integrity refuses symlink: {item}")
            continue
        if item.is_file() and not (len(rel.parts) == 1 and rel.name in _EXCLUDED_ROOT_FILES):
            regular_files.append(rel)
    return sorted(regular_files, key=lambda path: path.as_posix())


def _entries_as_read(root: Path) -> Iterator[Path]:
    """Every entry under *root*, yielded as each directory is read (never listed whole
    first, unlike ``Path.rglob``), so a walk budget stops a wide directory early. A
    linked directory is yielded, never entered, as ``rglob("*")`` does."""
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                yield Path(entry.path)


def package_payload_paths(package_path: Path) -> frozenset[str]:
    """The package-relative POSIX paths a package content hash covers."""
    return frozenset(path.as_posix() for path in _package_files(package_path))


@dataclass(frozen=True)
class PackageScan:
    """One walk of a package tree: every view the local-plugin verifier needs (#5838).

    ``payload`` and ``file_digests`` follow :func:`package_payload_paths`
    (links and special files skipped, ``.git``/``__pycache__`` and the root pin
    left out); each payload file is read once and ``file_digests`` holds the
    SHA-256 of exactly those bytes. ``regular`` maps every entry to its path
    when the tree holds only regular, singly-linked files, and is ``None`` on
    any link, junction, special or hard-linked file (``strict`` scans only).
    """

    payload: frozenset[str]
    file_digests: dict[str, str]
    regular: dict[str, Path] | None
    kept: dict[str, bytes]

    def digests(self, *, exclude: Collection[str] = (), legacy: bool = True) -> PackageDigests:
        """The package digests of the payload minus *exclude*, from the bytes already read."""
        legacy_hasher = hashlib.sha256() if legacy else None
        framed_hasher = hashlib.sha256()
        excluded = _exclusion(exclude)
        for rel in sorted(self.payload):
            if excluded(rel):
                continue
            if legacy_hasher is not None:
                legacy_hasher.update(rel.encode("utf-8"))
                legacy_hasher.update(self.kept[rel])
            framed_hasher.update(
                rel.encode("utf-8") + b"\0" + bytes.fromhex(self.file_digests[rel])
            )
        return PackageDigests(
            f"sha256:{legacy_hasher.hexdigest()}" if legacy_hasher else "",
            f"sha256:{framed_hasher.hexdigest()}",
        )


def scan_package_tree(root: Path, *, strict: bool = False) -> PackageScan:
    """Walk *root* once, without following links, and read each payload file once."""
    entries: list[tuple[str, tuple[str, ...], str, os.stat_result]] = []
    refused = False
    pending: list[tuple[str, tuple[str, ...]]] = [(os.fspath(root), ())]
    while pending:
        directory, parts = pending.pop()
        try:
            children = list(os.scandir(directory))
        except OSError:
            refused = True
            continue
        for child in children:
            info = child.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 0:
                info = os.lstat(child.path)  # Windows scandir leaves st_nlink at 0
            rel_parts = (*parts, child.name)
            if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_reparse_tag", 0):
                if strict or child.name not in _EXCLUDED_DIRS:  # the payload never covers them
                    pending.append((child.path, rel_parts))
                continue
            entries.append(("/".join(rel_parts), rel_parts, child.path, info))
    regular: dict[str, Path] | None = None
    if strict and not refused:
        regular = {}
        for rel, _parts, path, info in entries:
            if getattr(info, "st_reparse_tag", 0) or not (
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            ):
                regular = None
                break
            regular[rel] = Path(path)
    payload = {
        rel: path
        for rel, rel_parts, path, info in entries
        if stat.S_ISREG(info.st_mode)
        and not getattr(info, "st_reparse_tag", 0)
        and not any(part in _EXCLUDED_DIRS for part in rel_parts)
        and rel not in _EXCLUDED_ROOT_FILES
    }
    kept: dict[str, bytes] = {}
    file_digests: dict[str, str] = {}
    for rel in sorted(payload):
        with open(payload[rel], "rb") as handle:
            data = handle.read()
        kept[rel] = data
        file_digests[rel] = hashlib.sha256(data).hexdigest()
    return PackageScan(frozenset(payload), file_digests, regular, kept)


def framed_package_digests(file_digests: Mapping[str, str]) -> PackageDigests:
    """Framed package digest of a tree from its files' SHA-256 hex digests, no bytes held.

    *file_digests* maps package-relative POSIX paths of regular files to the
    SHA-256 of their bytes; payload selection is :func:`package_payload_paths`'s.
    The legacy stream needs the bytes themselves, so it is left empty.
    """
    framed_hasher = hashlib.sha256()
    for rel in sorted(file_digests):
        path = PurePosixPath(rel)
        if _excluded_payload_path(path, _EXCLUDED_DIRS, ()) or (
            len(path.parts) == 1 and path.name in _EXCLUDED_ROOT_FILES
        ):
            continue
        framed_hasher.update(rel.encode("utf-8") + b"\0" + bytes.fromhex(file_digests[rel]))
    return PackageDigests("", f"sha256:{framed_hasher.hexdigest()}")


def compute_native_bundle_hash(package_path: Path) -> str:
    """Fingerprint all native payload bytes and Git executable bits.

    This opt-in contract excludes only Git transport and the root APM pin.
    Existing package/lockfile fingerprints retain their historical semantics.
    """
    if package_path.is_symlink():
        raise PathTraversalError(f"Native bundle integrity refuses symlink: {package_path}")
    return _listed_native_hash(
        package_path, lambda _root: _package_files(package_path, native=True)
    )


# APM's own normalization output in a materialized plugin, never publisher content.
_APM_NORMALIZATION_ROOTS = ("apm.yml", ".apm")


def native_plugin_files(plugin_root: Path) -> list[Path]:
    """Relative paths of the native plugin file set a harness loads.

    The native bundle files minus APM's root ``apm.yml`` and root ``.apm/``,
    which legacy-plugin normalization synthesizes under ``apm_modules``.
    """
    return _package_files(plugin_root, native=True, skip_roots=_APM_NORMALIZATION_ROOTS)


def in_native_plugin_files(rel: PurePath) -> bool:
    """Whether a regular file at *rel* belongs to :func:`native_plugin_files`.

    The same filter without walking the tree: a file under ``.git/``, APM's
    root ``apm.yml`` or ``.apm/``, or a root pin marker is never deployed.
    """
    return not (
        _native_excluded(rel, _APM_NORMALIZATION_ROOTS)
        or (len(rel.parts) == 1 and rel.name in _EXCLUDED_ROOT_FILES)
    )


def compute_native_plugin_hash(plugin_root: Path) -> str:
    """Per-machine integrity hash of the native plugin file set: path, exec bit and bytes.

    Compares a deployed copy with its source on the same machine. Approval
    pins use :func:`compute_native_plugin_pin`, which leaves the exec bit out.
    """
    if plugin_root.is_symlink():
        raise PathTraversalError(f"Native plugin integrity refuses symlink: {plugin_root}")
    return _listed_native_hash(plugin_root, native_plugin_files)


def compute_native_plugin_pin(plugin_root: Path) -> str:
    """Portable approval pin of the native plugin file set: path and bytes.

    The exec bit is left out: Windows derives it from the file extension
    (``.cmd``, ``.bat``, ``.exe``) rather than the Git mode, so a pin that
    included it would differ across operating systems and an approval
    committed on one would park on the other.
    """
    if plugin_root.is_symlink():
        raise PathTraversalError(f"Native plugin integrity refuses symlink: {plugin_root}")
    return _listed_native_hash(plugin_root, native_plugin_files, include_mode=False)


def unpinned_apm_copy(plugin_root: Path) -> str | None:
    """Name a root ``.apm/`` file that is not a byte copy of a native plugin file.

    APM's normalization only copies plugin files into ``.apm/``, so every
    file there must equal some file :func:`native_plugin_files` covers;
    anything else is content the plugin pin would not bind. The one exception
    is the skill-source receipt legacy-plugin normalization writes beside the
    copies, and only when it is exactly the canonical receipt for this root.
    An Agent Plugin is loaded live and never normalized, so it gets none.
    """
    from apm_cli.deps.plugin_parser import canonical_normalization_receipt

    apm_dir = plugin_root / ".apm"
    if not apm_dir.exists():
        return None
    receipt = canonical_normalization_receipt(plugin_root)
    try:
        pinned = {
            hashlib.sha256((plugin_root / relative).read_bytes()).digest()
            for relative in native_plugin_files(plugin_root)
        }
        for path in sorted(apm_dir.rglob("*")):
            label = path.relative_to(plugin_root).as_posix()
            if path.is_symlink():
                return f"'{label}' is a symlink"
            if receipt is not None and path == receipt[0] and path.read_bytes() == receipt[1]:
                continue
            if path.is_file() and hashlib.sha256(path.read_bytes()).digest() not in pinned:
                return f"'{label}' is not a copy of a pinned plugin file"
    except (OSError, ValueError):
        return "'.apm/' cannot be read"
    return None


def _frame_entry(relative: PurePath, payload: bytes, mode: bytes = b"") -> bytes:
    """Frame one file: NUL-terminated relative path, optional mode, own digest.

    The single framing encoding behind every APM tree fingerprint. The NUL
    terminator and the fixed-length per-file digest keep entry boundaries
    unambiguous, so distinct file layouts cannot share one byte stream.
    """
    return relative.as_posix().encode("utf-8") + b"\0" + mode + hashlib.sha256(payload).digest()


_NATIVE_READ_BUDGET: ContextVar[list[int] | None] = ContextVar("native_read_budget", default=None)
# [entries left or None, directory depth limit or None] for the native file listing.
_NATIVE_WALK_BUDGET: ContextVar[list[int | None] | None] = ContextVar(
    "native_walk_budget", default=None
)


@contextmanager
def bounded_native_reads(
    max_bytes: int, *, max_entries: int | None = None, max_depth: int | None = None
) -> Iterator[None]:
    """Bound the bytes, and optionally the listing, the native plugin digests read here.

    Past *max_bytes* in total, past *max_entries* listed entries, or at a
    directory *max_depth* levels down, the digest raises ``OSError``
    (``EFBIG``), so a read-only caller (``apm list``) never reads or walks more
    than it budgeted, even when the tree grows after it was sized.
    """
    token = _NATIVE_READ_BUDGET.set([max_bytes])
    walk = None
    if max_entries is not None or max_depth is not None:
        walk = _NATIVE_WALK_BUDGET.set([max_entries, max_depth])
    try:
        yield
    finally:
        if walk is not None:
            _NATIVE_WALK_BUDGET.reset(walk)
        _NATIVE_READ_BUDGET.reset(token)


def _spend_walk(budget: list[int | None], item: Path, rel: PurePath) -> None:
    """Charge one listed entry to the walk budget; ``EFBIG`` once the tree outgrows it."""
    entries, depth = budget
    if entries is not None:
        budget[0] = entries - 1
        if entries <= 0:
            raise OSError(errno.EFBIG, f"Native plugin listing is over its entry budget: {item}")
    if depth is not None and len(rel.parts) >= depth and item.is_dir() and not item.is_symlink():
        raise OSError(errno.EFBIG, f"Native plugin listing is over its depth budget: {item}")


_ANCHORED_OPENS = (
    os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
)


@dataclass(frozen=True)
class _NativeRoot:
    """A native root bound to the directory it was listed as: path, identity, open fd."""

    path: Path
    identity: tuple[int, int]
    fd: int | None
    # The open directories of the member path being read, root first: (name, fd).
    chain: list[tuple[str, int]] = field(default_factory=list, compare=False, repr=False)


def _root_identity(root: Path) -> tuple[int, int]:
    """``(st_dev, st_ino)`` of *root* as listed; a link or non-directory root is refused."""
    info = root.lstat()
    if is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(errno.ELOOP, "native plugin root is a link or not a directory", str(root))
    return info.st_dev, info.st_ino


@contextmanager
def _opened_root(path: Path, identity: tuple[int, int]) -> Iterator[_NativeRoot]:
    """Open *path* once without following a link and require it to be the listed directory.

    A root, or any directory above it, swapped after the file list was taken
    opens a different directory (or a link), so the digest fails closed. Cost:
    one ``lstat`` before listing and one ``fstat`` here per digest; members then
    open relative to this one descriptor, each directory once (:func:`_anchored_dir`).
    """
    if not _ANCHORED_OPENS:
        yield _NativeRoot(path, identity, None)
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != identity:
            raise OSError(errno.ESTALE, "native plugin root changed after it was listed", str(path))
        root = _NativeRoot(path, identity, descriptor)
        try:
            yield root
        finally:
            _close_chain(root, 0)
    finally:
        os.close(descriptor)


def _close_chain(root: _NativeRoot, keep: int) -> None:
    while len(root.chain) > keep:
        os.close(root.chain.pop()[1])


def _anchored_dir(root: _NativeRoot, parts: tuple[str, ...]) -> int:
    """The descriptor of ``root/parts``, each directory opened relative to its verified
    parent (``O_NOFOLLOW``). Members are digested in sorted order, so a directory's
    members are contiguous: the open chain is reused and each directory is opened
    once per digest, holding at most one descriptor per level (#6342 perf)."""
    keep = 0
    while keep < min(len(parts), len(root.chain)) and root.chain[keep][0] == parts[keep]:
        keep += 1
    _close_chain(root, keep)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    for part in parts[keep:]:
        parent = root.chain[-1][1] if root.chain else root.fd
        root.chain.append((part, os.open(part, flags, dir_fd=parent)))
    return root.chain[-1][1] if root.chain else root.fd


def _anchored_member_fd(root: _NativeRoot, relative: PurePath) -> int:
    """Open ``root/relative`` read-only, following no link at any component under *root*.

    POSIX opens each directory relative to its verified parent descriptor
    (``O_NOFOLLOW``), starting at the root's own descriptor. Without ``dir_fd``
    (Windows) the root's identity and each ancestor are checked by ``lstat``.
    """
    parts = relative.parts
    if root.fd is not None:
        parent = _anchored_dir(root, tuple(parts[:-1]))
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    if _root_identity(root.path) != root.identity:
        raise OSError(
            errno.ESTALE, "native plugin root changed after it was listed", str(root.path)
        )
    ancestor = root.path
    for part in parts[:-1]:
        ancestor = ancestor / part
        if is_link_stat(ancestor.lstat()):
            raise OSError(errno.ELOOP, "native plugin member is under a link", str(ancestor))
    with open_regular_file(root.path / relative) as handle:
        return os.dup(handle.fileno())


def _read_native_member(root: _NativeRoot, relative: PurePath) -> tuple[bytes, int]:
    """One native plugin file and its mode, read as a regular file under *root* only.

    A member or any of its directories swapped for a link or a special file
    after the file list was taken raises ``OSError`` instead of reading
    outside the plugin root. The bytes are read on the anchored descriptor
    itself: no second open of it (#6342 perf).
    """
    budget = _NATIVE_READ_BUDGET.get()
    descriptor = _anchored_member_fd(root, relative)
    where = str(root.path / relative)
    try:
        mode = os.fstat(descriptor).st_mode
        if not stat.S_ISREG(mode):
            raise NotRegularFileError(errno.EINVAL, "not a regular file", where)
        limit = None if budget is None else budget[0] + 1
        chunks: list[bytes] = []
        size = 0
        while limit is None or size < limit:
            chunk = os.read(descriptor, 1 << 16 if limit is None else min(1 << 16, limit - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(descriptor)
    if budget is not None:
        budget[0] -= len(data)
        if budget[0] < 0:
            raise OSError(errno.EFBIG, "native plugin is over the read budget", where)
    return data, mode


def _hash_native_files(
    root_path: Path, files: list[Path], *, identity: tuple[int, int]
) -> dict[bool, str]:
    """Both digests of *files* under *root_path*, keyed by whether the exec bit is framed,
    bound to the directory *identity* it was listed as: one anchored walk serves both."""
    from apm_cli.utils.sealed_probe import verified_bytes

    digests = {True: hashlib.sha256(), False: hashlib.sha256()}
    with _opened_root(root_path, identity) as root:
        for relative in files:
            # A plugin sealed for its write is hashed on the bytes that are copied (#6802).
            sealed = verified_bytes(root_path / relative)
            if sealed is not None:
                data, mode = sealed, os.lstat(root_path / relative).st_mode
            else:
                data, mode = _read_native_member(root, relative)
            for include_mode, hasher in digests.items():
                flag = (b"x" if mode & stat.S_IXUSR else b"-") if include_mode else b""
                hasher.update(_frame_entry(relative, data, flag))
    return {
        include_mode: f"sha256:{hasher.hexdigest()}" for include_mode, hasher in digests.items()
    }


# The last few roots' digest pairs (#6342 perf): a root's integrity hash and approval pin
# come from one anchored walk. A pair is reused only while the root's identity, its file
# list and every member's lstat signature (taken BEFORE the walk) are unchanged; never
# for a sealed member or under a read budget, whose answers are not the plain tree's.
_DIGEST_PAIRS: dict[tuple, tuple[tuple, dict[bool, str]]] = {}
_DIGEST_PAIRS_MAX = 8


def _listed_native_hash(
    root: Path, list_files: Callable[[Path], list[Path]], *, include_mode: bool = True
) -> str:
    """Take the root's identity, list its files, then digest them bound to that identity."""
    identity = _root_identity(root)
    files = list_files(root)
    if _NATIVE_READ_BUDGET.get() is not None or _any_sealed(root, files):
        return _hash_native_files(root, files, identity=identity)[include_mode]
    key = (os.fspath(root), identity, tuple(path.as_posix() for path in files))
    signature = _members_signature(root, files)
    held = _DIGEST_PAIRS.pop(key, None)
    if held is not None and signature is not None and held[0] == signature:
        _DIGEST_PAIRS[key] = held
        return held[1][include_mode]
    digests = _hash_native_files(root, files, identity=identity)
    if signature is not None:
        while len(_DIGEST_PAIRS) >= _DIGEST_PAIRS_MAX:
            _DIGEST_PAIRS.pop(next(iter(_DIGEST_PAIRS)))
        _DIGEST_PAIRS[key] = (signature, digests)
    return digests[include_mode]


def _members_signature(root: Path, files: list[Path]) -> tuple | None:
    """Every member's lstat identity and change stamps, and every directory's on the way to
    it: a directory swapped for a link reads as a link here, so the anchored walk reruns."""
    directories = sorted({parent for relative in files for parent in PurePath(relative).parents})
    try:
        walked = tuple(
            (st.st_dev, st.st_ino, st.st_mode)
            for st in (os.lstat(root / directory) for directory in directories)
        )
        members = tuple(
            (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            for st in (os.lstat(root / relative) for relative in files)
        )
    except OSError:
        return None
    return walked, members


def _any_sealed(root: Path, files: list[Path]) -> bool:
    """Whether a seal binds any member: its bytes come from the seal, not the plain tree."""
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    return registry is not None and any(
        registry.member_digest(root / relative) is not None for relative in files
    )


def canonical_digest_of_chunks(chunks: Iterable[bytes]) -> str:
    """Return the sha256 hex of the canonical byte image of the bytes *chunks* yield.

    Text content (UTF-8-decodable and free of NUL bytes) is line-ending
    normalized CRLF -> LF, with bare CR preserved, so the deployed-file
    hash is platform-invariant (apm#1952): a file that git materializes
    as ``\\r\\n`` on Windows and ``\\n`` on POSIX hashes identically.
    Detection is content-based (not suffix-based) so integrator renames
    such as ``.md`` -> ``.mdc`` are still normalized.

    Binary content -- anything that is not valid UTF-8, or that contains
    a NUL byte (e.g. UTF-16, images) -- is hashed raw; normalizing it
    would be meaningless and could corrupt the integrity witness.

    Preserving bare CR (only ``\\r\\n`` collapses to ``\\n``) keeps the
    carriage-return smuggling vector hash-visible: solely the benign
    line-terminator difference is made invisible, never a lone ``\\r``
    that a terminal or parser could interpret as an overwrite. On line
    endings this aligns with the drift-replay normalizer
    (:func:`apm_cli.utils.normalization._normalize_line_endings`), so the
    ``content-integrity`` audit and the drift-replay audit no longer
    disagree about whether a CRLF/LF difference is a content change.
    (Drift-replay additionally strips BOM and build-id markers; this
    per-file integrity hash deliberately does not -- those remain
    hash-visible here.)

    Streaming, in bounded memory, with one hasher: until the first CRLF the raw and
    the canonical images are the same bytes. Only there does the raw image fork
    (a copy of the state), kept in case the content later proves binary. A ``\\r``
    ending one chunk waits for the next. CR and LF never occur inside a UTF-8
    sequence, so folding the bytes equals folding the decoded text.
    cost: one hash pass for LF text and binary content; a CRLF file hashes the
    bytes after its first CRLF twice (CPU only, no extra read).
    """
    text = hashlib.sha256()  # the canonical image; the raw bytes too until a CRLF folds
    raw = None  # the raw image, forked from text at the first CRLF
    decoder = codecs.getincrementaldecoder("utf-8")()
    is_text, carry = True, b""
    for chunk in chunks:
        if raw is not None:
            raw.update(chunk)
        if not is_text:
            if raw is None:
                text.update(chunk)
            continue
        try:
            decoder.decode(chunk)
            binary = b"\x00" in chunk
        except UnicodeDecodeError:
            binary = True
        data, carry = carry + chunk, b""
        if binary:
            is_text = False
            if raw is None:
                text.update(data)
            continue
        if raw is None and b"\r\n" in data:
            raw = text.copy()
            raw.update(data)
        if data.endswith(b"\r"):
            data, carry = data[:-1], b"\r"
        text.update(data.replace(b"\r\n", b"\n"))
    if is_text:
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            is_text = False
    text.update(carry)
    return text.hexdigest() if is_text or raw is None else raw.hexdigest()


def content_hash_of_bytes(raw: bytes) -> str:
    """Hash *raw* as :func:`compute_file_hash` hashes a file holding it."""
    return f"sha256:{canonical_digest(raw)}"


def compute_file_hash(file_path: Path) -> str:
    """Compute SHA-256 of a single file's content (line-ending-normalized).

    Used for per-deployed-file provenance checks before APM deletes a
    file recorded in ``deployed_files``. The path itself is not mixed
    in (unlike :func:`compute_package_hash`) because deployed files may
    be renamed by integrators (e.g. ``.md`` -> ``.mdc`` for Cursor).

    UTF-8 text content is hashed over its CRLF -> LF normalized form
    (bare CR preserved) so the hash is identical on every platform,
    regardless of whether git ``core.autocrlf`` materialized the file
    with ``\\n`` or ``\\r\\n`` (apm#1952). This makes the record side
    (``apm install``) and the verify side (``apm audit``) symmetric by
    construction across operating systems. Binary content (non-UTF-8 or
    containing a NUL byte) is hashed raw. See :func:`canonical_digest_of_chunks`
    for the security rationale.

    Args:
        file_path: File to hash.

    Returns:
        Hash string in format ``"sha256:<hex_digest>"``. Returns the
        empty-content hash when the path does not exist or is not a
        regular file.
    """
    if not file_path.is_file() or file_path.is_symlink():
        return _EMPTY_HASH
    return f"sha256:{canonical_digest(file_path.read_bytes())}"


def hash_of_identity(file_path: Path, identity: object) -> str | None:
    """:func:`compute_file_hash` of *file_path*, read through one open handle whose
    fstat identity is *identity* (``(st_dev, st_ino)`` from the caller's stat);
    ``None`` when the path now names another file or is not a regular file.
    A file swapped after it was judged is never hashed in its place (#7480)."""
    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(file_path) as handle:
            found = os.fstat(handle.fileno())
            if isinstance(identity, tuple) and (found.st_dev, found.st_ino) != identity:
                return None
            return content_hash_of_bytes(handle.read())
    except OSError:
        return None


def names_identity(file_path: Path, identity: object) -> bool:
    """Whether *file_path* still names the file *identity* (``(st_dev, st_ino)``)
    names: a hard-link alias reusing a digest read through another path (#7480)."""
    from apm_cli.utils.path_security import open_regular_file

    if not isinstance(identity, tuple):
        return True  # no inode: the memo is keyed by this path itself
    try:
        with open_regular_file(file_path) as handle:  # a link leaf is refused, as when hashing
            found = os.fstat(handle.fileno())
    except OSError:
        return False
    return (found.st_dev, found.st_ino) == identity


def exact_hash_of_bytes(raw: bytes) -> str:
    """Hash *raw* as is, without line-ending normalization (#4863).

    For evidence that must notice a line-ending-only change, such as what the
    deploy journal saw at a path; :func:`compute_file_hash` would not.
    """
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def compute_exact_file_hash(file_path: Path) -> str:
    """:func:`exact_hash_of_bytes` of the regular file at *file_path*."""
    return exact_hash_of_bytes(file_path.read_bytes())


def text_write_hash(
    data: str, *, encoding: str = "utf-8", newline: str | None = "", lf: bool = False
) -> str:
    """The exact bytes hash a text write of *data* leaves, line endings included (#4863).

    *newline* is ``open``'s: ``None`` writes ``\\n`` as ``os.linesep``, ``""``
    and ``"\\n"`` write *data* as is. *lf* first turns CRLF into LF, as
    ``write_text_lf`` and a normalizing ``atomic_write_text`` do.
    """
    if lf:
        data = normalize_crlf_to_lf(data)
    newline = os.linesep if newline is None else newline
    if newline not in ("", "\n"):
        data = data.replace("\n", newline)
    return exact_hash_of_bytes(data.encode(encoding))


def text_write_size(data: str, *, lf: bool = False) -> int:
    """The byte length of the UTF-8 text :func:`text_write_hash` hashes (#5411)."""
    return len((normalize_crlf_to_lf(data) if lf else data).encode("utf-8"))


def canonical_digest(raw: bytes) -> str:
    """Return the hex digest :func:`compute_file_hash` records for *raw* bytes."""
    return canonical_digest_of_chunks((raw,))


def verify_package_hash(
    package_path: Path,
    expected_hash: str,
    *,
    exclude: Collection[str] = (),
    framed: bool,
    whole_tree: bool = False,
) -> bool:
    """Verify a package's content matches the expected hash.

    Args:
        package_path: Root directory of the installed package.
        expected_hash: Expected hash string (e.g., ``"sha256:abc123..."``).
        exclude: Carried licence paths, as for :func:`compute_package_hash`.
        framed: The stream *expected_hash* was recorded in; a lock row's
            ``content_hash_framed``.
        whole_tree: Also fail when the hash does not cover the whole tree
            (see :func:`_whole_tree_hash`), in one walk.

    Returns:
        True if hash matches, False if mismatch.
    """
    if whole_tree:
        try:
            digest = _whole_tree_hash(package_path, exclude, framed=framed)
        except OSError:
            return False
        return digest is not None and same_package_digest(digest, expected_hash)
    return same_package_digest(
        compute_package_hash(package_path, exclude=exclude, framed=framed), expected_hash
    )


def same_package_digest(left: str, right: str) -> bool:
    """Compare two SHA-256 digests, accepting bare hex and the ``sha256:`` envelope alike."""

    def _hex(value: str) -> str:
        return value.strip().lower().removeprefix("sha256:")

    return bool(left) and bool(right) and _hex(left) == _hex(right)
