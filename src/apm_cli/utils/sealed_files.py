"""Verified file bytes that readers use instead of the file on disk (#5838).

A cached local plugin image is reused only after its manifest, skill-source
receipt and deployable members were checked against its source and a fresh
in-memory synthesis. The image stays writable for the rest of the command, so
readers take the verified manifest and receipt from here, and a member is
deployed only from bytes that hash to its verified digest.

Seals live for one CLI invocation: :func:`apm_cli.core.invocation_memo.invocation_scope`
clears them when a command starts and ends, so nothing sealed by one command
answers another. Keys are logical absolute paths, never resolved, so a link
swapped in after the check cannot redirect a lookup; each image root is sealed
both as given and resolved.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

from apm_cli.utils.sealed_probe import MemberTooLargeError
from apm_cli.utils.stat_token import clock_is_host, stamp_of
from apm_cli.utils.stat_token import trusted as stamp_trusted

_LOCK = threading.Lock()
_FILES: dict[str, bytes] = {}
_MEMBERS: dict[str, str] = {}
# Paths a seal recorded as absent (#6802): a file appearing there later stays absent.
_ABSENT: set[str] = set()
# Stamp trust lives on the invocation scope (core.invocation_memo), never here:
# outside a scope, or while scopes overlap, nothing is trusted and every read
# hashes. Its tables, see _trust(): member -> the (st_dev, st_ino, st_size,
# st_mtime_ns, st_ctime_ns) its seal was taken on (a read whose open descriptor
# still shows it serves the bytes without hashing them again; ctime cannot be set
# from user space, so a same-size rewrite with its mtime put back is seen); the
# members whose stamp utils.stat_token trusts (written a full racy window before
# their own read, never on Windows, where ctime is the creation time); and member
# -> whether this host's clock stamps its filesystem (judged once per seal).
_TRUST_MEMO = "sealed_files.trust"
_ROOTS: dict[str, str] = {}
# Root -> (dependency key, the token its seal returned): integrate binds to that object.
_SEALS: dict[str, tuple[str, object]] = {}
# Root -> its members' keys and digests, so a lookup touches one image only.
_ROOT_MEMBERS: dict[str, dict[str, str]] = {}
# Directory -> the member keys below it, built once per seal: a listing touches
# only its own members, so listing S skills of one image costs O(M), not O(S*M).
_DIR_MEMBERS: dict[str, set[str]] = {}
# Root -> the directory keys it indexed, so unsealing drops exactly those.
_ROOT_DIRS: dict[str, set[str]] = {}


class SealedImageChangedError(RuntimeError):
    """A sealed image member changed between its verification and its deployment."""


def changed_error(path: str | Path) -> SealedImageChangedError:
    """The one refusal for sealed member *path*: changed, deleted or added after its seal.

    It names the plugin and the member path relative to its image.
    """
    from apm_cli.core.remediation import SEALED_IMAGE_CHANGED
    from apm_cli.utils.diagnostics import printable_ascii_text

    key = _key(path)
    with _LOCK:
        root = _sealed_root(os.path.dirname(key)) or ""
        owner = _ROOTS.get(root, "")
    member = key[len(root) + 1 :].replace(os.sep, "/") if root else os.fspath(path)
    return SealedImageChangedError(
        f"The cached copy of {owner} changed while it was being installed "
        f"({printable_ascii_text(member)}); nothing was recorded. "
        f"{SEALED_IMAGE_CHANGED.sentence()}"
    )


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def _forms(root: str | Path) -> set[str]:
    return {_key(root), _key(Path(root).resolve())}


def _trust() -> tuple[dict[str, tuple[int, ...]], set[str], dict[str, bool]] | None:
    """This invocation's stamp tables (stamps, trusted, host clock), None outside one.

    Taken before ``_LOCK``: invocation_scope resets this registry under its own lock.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TRUST_MEMO)
    if memo is None:
        return None
    return (
        memo.setdefault("stamps", {}),
        memo.setdefault("trusted", set()),
        memo.setdefault("host", {}),
    )


def reset() -> None:
    """Forget every seal (a command starts or ends)."""
    with _LOCK:
        _FILES.clear()
        _MEMBERS.clear()
        _ABSENT.clear()
        _ROOTS.clear()
        _SEALS.clear()
        _ROOT_MEMBERS.clear()
        _DIR_MEMBERS.clear()
        _ROOT_DIRS.clear()


def seal_image(
    root: str | Path,
    files: dict[str, bytes],
    members: dict[str, str],
    *,
    owner: str = "",
    key: str = "",
    stamps: dict[str, tuple[int, ...]] | None = None,
    verified_at: dict[str, int] | None = None,
    ctime_is_change_time: bool | None = None,
    host_clock: bool | None = None,
) -> object:
    """Serve *files* (relative path -> bytes) and bind *members* (relative path -> sha256).

    *ctime_is_change_time* states the platform's ctime rule (default: this
    platform's, :func:`apm_cli.utils.stat_token.platform_ctime_is_change_time`);
    where ctime is the creation time no token is trusted and every read hashes.
    *host_clock* says whether this host's clock stamps *root*'s filesystem
    (default: one :func:`apm_cli.utils.stat_token.clock_is_host` per seal); only
    then is a stamp trusted (a fine-grained one after the short window), so a
    member on a filesystem stamped by another clock is hashed on every read.
    *owner* names the plugin in a refusal. *stamps* (relative path ->
    ``(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)`` of the file the digest
    was taken from) lets
    :func:`read_sealed` serve an unchanged member without hashing it again, once
    that file was last written a full racy window before *verified_at* (relative
    path -> ``time.time_ns()`` taken just before its bytes were read); a member
    with no verification time stays racy and is hashed on read.
    Returns this seal's token: :func:`seal_of` answers it for (*root*, *key*)
    until the image is unsealed or sealed again.
    """
    token = object()
    trust = _trust()
    if host_clock is None:
        host_clock = bool(stamps) and trust is not None and clock_is_host(root)
    with _LOCK:
        for base in _forms(root):
            _ROOTS[base] = owner or Path(root).name
            _SEALS[base] = (key, token)
            for relative, data in files.items():
                _FILES[_key(os.path.join(base, relative))] = data
            bound = {
                _key(os.path.join(base, relative)): digest for relative, digest in members.items()
            }
            _MEMBERS.update(bound)
            # Trust belongs to the seal that judged it: every member this root bound,
            # before or now, starts untrusted, and only this seal's stamps may
            # trust it again.
            if trust is not None:
                _forget_trust(trust, {*_ROOT_MEMBERS.get(base, {}), *bound})
            for relative, stamp in (stamps or {}).items() if trust is not None else ():
                member = _key(os.path.join(base, relative))
                trust[0][member] = stamp
                trust[2][member] = host_clock
                # Judged at this member's own read, never at the seal: hashing the
                # rest of an image may take longer than the racy window.
                read_at = (verified_at or {}).get(relative)
                if read_at is not None and stamp_trusted(
                    stamp,
                    read_at,
                    ctime_is_change_time=ctime_is_change_time,
                    host_clock=host_clock,
                ):
                    trust[1].add(member)
            _ROOT_MEMBERS.setdefault(base, {}).update(bound)
            _index_directories(base, bound)
    return token


def bind_files(files: dict[str, bytes]) -> None:
    """Serve these exact bytes for these paths for the rest of the command (#6802).

    No image root is sealed, so every other path reads as before. An approved
    hook bundle is bound when its package is written: the pin is checked on
    these bytes and the parse and the copy consume them.
    """
    import hashlib

    if _trust() is None:
        return  # outside a command's invocation scope nothing is bound (no leak)
    with _LOCK:
        for path, data in files.items():
            key = _key(path)
            if key in _MEMBERS or _sealed_root(os.path.dirname(key)) is not None:
                continue  # an image seal already verifies it: never rebind its digest
            _FILES[key] = data
            _MEMBERS[key] = hashlib.sha256(data).hexdigest()


def bind_absent(paths) -> None:
    """Record *paths* as absent for the rest of the command (#6802).

    A lookup the seal judged (which ``package.json`` governs a hook) keeps its
    answer: a file created at one of these paths afterwards is not consulted. A
    path a seal already verified is never recorded absent: its seal refuses it
    once it is missing, so the lookup cannot skip it.
    """
    if _trust() is None:
        return  # outside a command's invocation scope nothing is bound (no leak)
    with _LOCK:
        _ABSENT.update(key for key in map(_key, paths) if key not in _MEMBERS)


def sealed_absent(path: str | Path) -> bool:
    """Whether a seal recorded *path* as absent."""
    with _LOCK:
        return _key(path) in _ABSENT


def _index_directories(base: str, keys) -> None:
    """File each member key under every directory from its parent up to *base*."""
    indexed = _ROOT_DIRS.setdefault(base, set())
    for key in keys:
        directory = os.path.dirname(key)
        while True:
            _DIR_MEMBERS.setdefault(directory, set()).add(key)
            indexed.add(directory)
            if directory == base or len(directory) <= len(base):
                break
            directory = os.path.dirname(directory)


def _forget_trust(trust: tuple[dict, set, dict], members) -> None:
    for member in members:
        trust[0].pop(member, None)
        trust[1].discard(member)
        trust[2].pop(member, None)


def unseal_image(root: str | Path) -> None:
    """Drop every seal under *root*: APM is rewriting or removing that image."""
    trust = _trust()
    with _LOCK:
        for base in _forms(root):
            _ROOTS.pop(base, None)
            _SEALS.pop(base, None)
            rooted = _ROOT_MEMBERS.pop(base, {})
            for key in rooted:
                _MEMBERS.pop(key, None)
            if trust is not None:
                _forget_trust(trust, rooted)
            for directory in _ROOT_DIRS.pop(base, ()):
                _DIR_MEMBERS.pop(directory, None)
            prefix = base + os.sep
            for key in [key for key in _FILES if key.startswith(prefix)]:
                del _FILES[key]


def sealed(path: str | Path) -> bytes | None:
    """The verified bytes for *path*, or None when it was never sealed."""
    with _LOCK:
        return _FILES.get(_key(path))


def sealed_owner(path: str | Path) -> str:
    """The plugin whose sealed image holds *path* ("" when none does)."""
    key = _key(path)
    with _LOCK:
        root = _sealed_root(os.path.dirname(key))
        return "" if root is None else _ROOTS[root]


def member_digest(path: str | Path) -> str | None:
    """The digest a copy of *path* must have, or None when *path* is not in a sealed image.

    A path under a sealed image root with no bound digest returns ``""``, which
    no copy matches: an unexpected member is refused, never deployed unchecked.
    """
    key = _key(path)
    with _LOCK:
        if key in _MEMBERS:
            return _MEMBERS[key]
        return None if _sealed_root(os.path.dirname(key)) is None else ""


def seal_of(root: str | Path, key: str) -> object | None:
    """The token of the seal on *root* made for *key*, or None."""
    with _LOCK:
        entry = _SEALS.get(_key(root))
    return entry[1] if entry is not None and entry[0] == key else None


def seal_identity(root: str | Path) -> object | None:
    """The token of the seal on *root* itself, whatever key made it, or None (#6704).

    Both forms of a sealed root (as given and resolved) carry the same token, so a
    path whose resolved folder carries another token was swapped after the seal.
    """
    with _LOCK:
        entry = _SEALS.get(_key(root))
    return None if entry is None else entry[1]


def member_name(relative: str) -> str:
    """*relative* (a "/"-separated path) in the form :func:`members_under` lists it.

    Seal keys are case-folded where the platform folds case (Windows), so a
    walked name is compared only after the same folding.
    """
    return os.path.normcase(relative).replace(os.sep, "/")


def members_under(directory: str | Path) -> frozenset[str] | None:
    """The bound members below *directory*, relative to it, or None when it is not sealed.

    Names are "/"-separated and case-folded as :func:`member_name` folds them.
    """
    directory_key = _key(directory)
    base = directory_key + os.sep
    with _LOCK:
        root = _sealed_root(directory_key)
        if root is None:
            return None
        return frozenset(
            key[len(base) :].replace(os.sep, "/") for key in _DIR_MEMBERS.get(directory_key, ())
        )


def _sealed_root(key: str) -> str | None:
    """The sealed image root at or above *key*, found by its parents (O(depth))."""
    while True:
        if key in _ROOTS:
            return key
        parent = os.path.dirname(key)
        if parent == key:
            return None
        key = parent


def read_sealed(
    path: str | Path,
    *,
    ctime_is_change_time: bool | None = None,
    max_bytes: int | None = None,
) -> bytes | None:
    """The single reader of a sealed image member: the bytes to scan, parse or copy.

    None when *path* is in no sealed image. A synthesized file is served from its
    seal; any other member is read once and that buffer is returned only when it
    hashes to the member's bound digest. A member changed, deleted or added after
    the seal raises :func:`changed_error`; it is never skipped. A member over
    *max_bytes* raises :class:`MemberTooLargeError` before it is buffered, and is
    never returned (#6825 review). cost: one fstat per read, already taken.
    """
    import hashlib

    digest = member_digest(path)
    if digest is None:
        return None
    synthesized = sealed(path)
    if synthesized is not None:
        if max_bytes is not None and len(synthesized) > max_bytes:
            raise MemberTooLargeError(path, len(synthesized), max_bytes)
        return synthesized
    if not digest:  # under a sealed image, but no member was verified there
        raise changed_error(path)
    read_at = time.time_ns()
    try:
        data, status, after = _read_regular_file_status(path, max_bytes=max_bytes)
    except OSError as exc:
        raise changed_error(path) from exc
    except MemberTooLargeError as exc:
        if _stamped_size_differs(path, exc.size):
            raise changed_error(path) from exc
        raise
    member = _key(path)
    trust = _trust()
    with _LOCK:
        stamp = trust[0].get(member) if trust is not None else None
        trusted = trust is not None and member in trust[1]
        host_clock = trust is not None and trust[2].get(member, False)
    # The open descriptor still shows the very file the digest was taken from, and
    # that file was not written inside the seal's mtime tick.
    # The descriptor is stamped before and after the read: an edit landing during
    # the read moves the second stamp, so the buffer is hashed (and refused if it
    # changed), never served under the trusted stamp.
    matches = stamp is not None and stamp_of(status) == stamp == stamp_of(after)
    if matches and trusted:
        return data
    if hashlib.sha256(data).hexdigest() != digest:
        raise changed_error(path)
    # Verified once, the stamp is trusted for later reads only after its timestamp
    # tick has passed: inside it a same-size edit can keep the whole stamp.
    if (
        trust is not None
        and matches
        and stamp_trusted(
            stamp, read_at, ctime_is_change_time=ctime_is_change_time, host_clock=host_clock
        )
    ):
        with _LOCK:
            trust[1].add(member)
    return data


def _stamped_size_differs(path: str | Path, size: int) -> bool:
    """Whether *path*'s seal stamped a size other than *size* (it changed since)."""
    trust = _trust()
    with _LOCK:
        stamp = trust[0].get(_key(path)) if trust is not None else None
    return stamp is not None and stamp[2] != size


def _read_regular_file(path: str | Path) -> bytes:
    """*path*'s bytes in one read, never through a final link and never blocking."""
    return _read_regular_file_status(path)[0]


def _read_regular_file_status(
    path: str | Path, *, max_bytes: int | None = None
) -> tuple[bytes, os.stat_result, os.stat_result]:
    """*path*'s bytes and its open descriptor's status before and after the read,
    never through a final link and never blocking.

    A link swapped in for a member is refused at open (``O_NOFOLLOW``; an
    ``lstat`` where the platform lacks it); a FIFO or device opens without
    blocking (``O_NONBLOCK``) and is refused before any read. A file over
    *max_bytes* (by its descriptor's size, or growing past it mid-read) raises
    :class:`MemberTooLargeError` without buffering the rest.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    if not nofollow and not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(f"not a regular file: {path}")
    fd = os.open(path, flags)
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode):
            raise OSError(f"not a regular file: {path}")
        if max_bytes is not None and status.st_size > max_bytes:
            raise MemberTooLargeError(path, status.st_size, max_bytes)
        chunks = []
        total = 0
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise MemberTooLargeError(path, total, max_bytes)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    return b"".join(chunks), status, after
