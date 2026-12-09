"""Deterministic SHA-256 content hashing for package integrity verification."""

import hashlib
import json
import os
import stat
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

from apm_cli.install.cache_pin import MARKER_FILENAME as _APM_PIN_MARKER
from apm_cli.utils.atomic_io import normalize_crlf_to_lf
from apm_cli.utils.path_security import PathTraversalError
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
# ``.apm-lfs.json`` names the files deps/lfs_hydration turned from Git LFS
# pointers into content (#5828). It is APM's own record, never package content.
LFS_SIDECAR = ".apm-lfs.json"
_EXCLUDED_ROOT_FILES = {_APM_PIN_MARKER, LFS_SIDECAR}
_LFS_OID_CHARS = frozenset("0123456789abcdef")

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


def canonical_lfs_pointer(oid: str, size: int) -> bytes:
    """Re-derive the git-lfs v1 pointer bytes for ``(oid, size)``."""
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {size}\n".encode(
        "ascii"
    )


_LFS_SIDECAR_MAX_BYTES = 1024 * 1024


def read_lfs_sidecar(package_path: Path) -> dict[str, tuple[str, int]]:
    """Package-relative path -> ``(oid, size)`` from a package's LFS sidecar.

    The sidecar lives in user-writable ``apm_modules``, so it only names paths
    to check: a path is hashed in pointer form solely when its bytes have
    exactly that sha256 and size (:func:`lfs_canonical_bytes`). It is read
    no-follow and bounded; a link, a non-regular or oversized file reads as
    empty, so every file hashes raw.
    """
    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(package_path / LFS_SIDECAR) as handle:
            raw = handle.read(_LFS_SIDECAR_MAX_BYTES + 1)
        if len(raw) > _LFS_SIDECAR_MAX_BYTES:
            return {}
        data = json.loads(raw.decode("utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    entries: dict[str, tuple[str, int]] = {}
    for path, entry in (data.get("objects") or {}).items() if isinstance(data, dict) else ():
        oid, size = (entry.get("oid"), entry.get("size")) if isinstance(entry, dict) else (0, 0)
        if (
            isinstance(path, str)
            and isinstance(oid, str)
            and len(oid) == 64
            and set(oid) <= _LFS_OID_CHARS
            and type(size) is int
            and size >= 0
        ):
            entries[path] = (oid, size)
    return entries


# Normalized deployed path -> (oid, size) of each hydrated LFS file it may have
# been deployed from. Bound by provenance, never by content alone (#5828).
_LFS_DEPLOYED: dict[str, frozenset[tuple[str, int]]] = {}


def _deployed_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def reset_lfs_objects() -> None:
    """Forget every deployed LFS binding: ``invocation_scope`` calls this per command."""
    _LFS_DEPLOYED.clear()


def note_lfs_hydrated() -> None:
    """A package was just hydrated: sidecars read earlier in this invocation are stale."""
    from apm_cli.core.invocation_memo import invocation_memo

    loaded = invocation_memo("lfs-sidecars")
    if loaded is not None:
        loaded.clear()


def register_deployed_lfs(
    deploy_root: Path, deployed_files, objects: dict[str, tuple[str, int]]
) -> None:
    """Bind each deployed file copied from a hydrated path to that path's pointer.

    *objects* is one package's sidecar and *deployed_files* that same
    package's deployed paths. A deployed file is bound when its last path
    components equal the hydrated path's (a deployed skill keeps its own
    layout). Another package's file, project content, or another path with
    the same bytes stays raw. Paths that share a suffix keep every candidate,
    and a bound file hashes in pointer form only when its own bytes match one
    candidate's ``(oid, size)`` (:func:`lfs_canonical_bytes`).
    """
    if not objects:
        return
    tails: dict[tuple[str, ...], set[tuple[str, int]]] = {}
    for rel, entry in objects.items():
        tails.setdefault(PurePosixPath(rel).parts[-2:], set()).add(entry)
    for rel in deployed_files or ():
        if not isinstance(rel, str) or "://" in rel:
            continue
        parts = PurePosixPath(rel.replace("\\", "/")).parts
        candidates = tails.get(parts[-2:]) or tails.get(parts[-1:])
        if candidates:
            key = _deployed_key(Path(deploy_root) / rel)
            _LFS_DEPLOYED[key] = _LFS_DEPLOYED.get(key, frozenset()) | candidates


def load_locked_lfs_objects(deploy_root: Path, dependencies, claims=None) -> None:
    """Bind the deployed copies of every locked dependency's hydrated LFS files.

    *dependencies* holds lock rows (or their dicts), or maps keys to them;
    *claims* optionally maps those keys to this run's deployed files (objects
    with ``current_files``), which replace the rows' ``deployed_files``. One
    bounded no-follow open per install root, each root at most once per
    invocation until a package is hydrated: a project without LFS content
    costs one failed open per dependency and no read.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.deps.lfs_hydration import lfs_install_roots

    loaded = invocation_memo("lfs-sidecars")
    for key, locked, root in lfs_install_roots(deploy_root, dependencies):
        objects = loaded.get(root) if loaded is not None else None
        if objects is None:
            objects = read_lfs_sidecar(root)
            if loaded is not None:
                loaded[root] = objects
        if objects:
            claim = (claims or {}).get(key)
            files = getattr(claim, "current_files", None) if claim is not None else None
            register_deployed_lfs(deploy_root, files or locked.deployed_files, objects)


def lfs_canonical_bytes(payload: bytes, entry: tuple[str, int] | None) -> bytes:
    """*payload* in canonical git form: its LFS pointer when it is that object's content.

    The pointer is re-derived from ``(oid, size)``, never read from the
    sidecar, and only for bytes whose sha256 and size match; anything else
    (a forged entry, a plain file, edited content) is hashed raw (#5828).
    """
    if (
        entry is not None
        and len(payload) == entry[1]
        and hashlib.sha256(payload).hexdigest() == entry[0]
    ):
        return canonical_lfs_pointer(*entry)
    return payload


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
            :mod:`apm_cli.deps.carried_license`). Callers pass them from the
            download result or the lockfile record, never from disk, so the
            hash keeps describing the upstream payload.
    """
    legacy_digest, framed = _hash_package_tree(package_path, exclude, legacy=legacy, framed=True)
    return PackageDigests(legacy_digest, framed)


def _hash_package_tree(
    package_path: Path, exclude: Collection[str], *, legacy: bool, framed: bool
) -> tuple[str, str]:
    """Feed only the requested streams; an unrequested stream returns ``""``."""
    if not package_path.is_dir():
        return (_EMPTY_HASH if legacy else ""), (_EMPTY_HASH if framed else "")
    legacy_hasher = hashlib.sha256() if legacy else None
    framed_hasher = hashlib.sha256() if framed else None
    lfs = read_lfs_sidecar(package_path)
    for rel_path in _package_files(package_path):
        if exclude and rel_path.as_posix() in exclude:
            continue
        payload = (package_path / rel_path).read_bytes()
        if lfs:
            payload = lfs_canonical_bytes(payload, lfs.get(rel_path.as_posix()))
        if legacy_hasher is not None:
            legacy_hasher.update(rel_path.as_posix().encode("utf-8"))
            legacy_hasher.update(payload)
        if framed_hasher is not None:
            framed_hasher.update(_frame_entry(rel_path, payload))
    return (
        f"sha256:{legacy_hasher.hexdigest()}" if legacy_hasher else "",
        f"sha256:{framed_hasher.hexdigest()}" if framed_hasher else "",
    )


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


def _package_files(
    package_path: Path, *, native: bool = False, skip_roots: tuple[str, ...] = ()
) -> list[Path]:
    """Select canonical payload paths without following publisher symlinks."""
    regular_files: list[Path] = []
    excluded = {".git"} if native else _EXCLUDED_DIRS
    for item in package_path.rglob("*"):
        rel = relative_to(item, package_path)
        if _excluded_payload_path(rel, excluded, skip_roots):
            continue
        if item.is_symlink():
            if native:
                raise PathTraversalError(f"Native bundle integrity refuses symlink: {item}")
            continue
        if item.is_file() and not (len(rel.parts) == 1 and rel.name in _EXCLUDED_ROOT_FILES):
            regular_files.append(rel)
    return sorted(regular_files, key=lambda path: path.as_posix())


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
        for rel in sorted(self.payload):
            if rel in exclude:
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


def compute_native_bundle_hash(package_path: Path) -> str:
    """Fingerprint all native payload bytes and Git executable bits.

    This opt-in contract excludes only Git transport and the root APM pin.
    Existing package/lockfile fingerprints retain their historical semantics.
    """
    if package_path.is_symlink():
        raise PathTraversalError(f"Native bundle integrity refuses symlink: {package_path}")
    return _hash_native_files(package_path, _package_files(package_path, native=True))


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
        _excluded_payload_path(rel, {".git"}, _APM_NORMALIZATION_ROOTS)
        or (len(rel.parts) == 1 and rel.name in _EXCLUDED_ROOT_FILES)
    )


def compute_native_plugin_hash(plugin_root: Path) -> str:
    """Per-machine integrity hash of the native plugin file set: path, exec bit and bytes.

    Compares a deployed copy with its source on the same machine. Approval
    pins use :func:`compute_native_plugin_pin`, which leaves the exec bit out.
    """
    if plugin_root.is_symlink():
        raise PathTraversalError(f"Native plugin integrity refuses symlink: {plugin_root}")
    return _hash_native_files(plugin_root, native_plugin_files(plugin_root))


def compute_native_plugin_pin(plugin_root: Path) -> str:
    """Portable approval pin of the native plugin file set: path and bytes.

    The exec bit is left out: Windows derives it from the file extension
    (``.cmd``, ``.bat``, ``.exe``) rather than the Git mode, so a pin that
    included it would differ across operating systems and an approval
    committed on one would park on the other.
    """
    if plugin_root.is_symlink():
        raise PathTraversalError(f"Native plugin integrity refuses symlink: {plugin_root}")
    return _hash_native_files(plugin_root, native_plugin_files(plugin_root), include_mode=False)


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


def _frame_entry(relative: Path, payload: bytes, mode: bytes = b"") -> bytes:
    """Frame one file: NUL-terminated relative path, optional mode, own digest.

    The single framing encoding behind every APM tree fingerprint. The NUL
    terminator and the fixed-length per-file digest keep entry boundaries
    unambiguous, so distinct file layouts cannot share one byte stream.
    """
    return relative.as_posix().encode("utf-8") + b"\0" + mode + hashlib.sha256(payload).digest()


def _hash_native_files(root: Path, files: list[Path], *, include_mode: bool = True) -> str:
    hasher = hashlib.sha256()
    for relative in files:
        path = root / relative
        mode = b"x" if path.stat().st_mode & stat.S_IXUSR else b"-"
        hasher.update(_frame_entry(relative, path.read_bytes(), mode if include_mode else b""))
    return f"sha256:{hasher.hexdigest()}"


def _canonical_hash_bytes(raw: bytes) -> bytes:
    """Return the canonical byte image used for per-file content hashing.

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
    """
    if b"\x00" in raw:
        return raw
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    return normalize_crlf_to_lf(text).encode("utf-8")


def content_hash_of_bytes(raw: bytes) -> str:
    """Hash *raw* as :func:`compute_file_hash` hashes a file holding it."""
    return f"sha256:{hashlib.sha256(_canonical_hash_bytes(raw)).hexdigest()}"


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
    containing a NUL byte) is hashed raw. See :func:`_canonical_hash_bytes`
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
    return f"sha256:{canonical_digest(file_path.read_bytes(), file_path)}"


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


def canonical_digest(raw: bytes, path: Path | None = None) -> str:
    """Return the hex digest :func:`compute_file_hash` records for *raw* bytes.

    *raw* read from a deployed *path* that was copied from a hydrated LFS file
    (:func:`load_locked_lfs_objects`) is digested in its pointer form, so every
    record and verify site sees one hash with and without git-lfs (#5828).
    """
    candidates = _LFS_DEPLOYED.get(_deployed_key(path)) if _LFS_DEPLOYED and path else None
    if candidates and any(size == len(raw) for _, size in candidates):
        own = (hashlib.sha256(raw).hexdigest(), len(raw))
        if own in candidates:  # the bytes are the object: one hash, no re-check
            raw = canonical_lfs_pointer(*own)
    return hashlib.sha256(_canonical_hash_bytes(raw)).hexdigest()


def verify_package_hash(
    package_path: Path,
    expected_hash: str,
    *,
    exclude: Collection[str] = (),
    framed: bool,
) -> bool:
    """Verify a package's content matches the expected hash.

    Args:
        package_path: Root directory of the installed package.
        expected_hash: Expected hash string (e.g., ``"sha256:abc123..."``).
        exclude: Carried licence paths, as for :func:`compute_package_hash`.
        framed: The stream *expected_hash* was recorded in; a lock row's
            ``content_hash_framed``.

    Returns:
        True if hash matches, False if mismatch.
    """
    return same_package_digest(
        compute_package_hash(package_path, exclude=exclude, framed=framed), expected_hash
    )


def same_package_digest(left: str, right: str) -> bool:
    """Compare two SHA-256 digests, accepting bare hex and the ``sha256:`` envelope alike."""

    def _hex(value: str) -> str:
        return value.strip().lower().removeprefix("sha256:")

    return bool(left) and bool(right) and _hex(left) == _hex(right)
