"""Centralised path-security helpers for APM CLI.

Every filesystem operation whose target is derived from user-controlled
input (dependency strings, ``virtual_path``, ``apm.yml`` fields) **must**
pass through one of these guards before touching the disk.

Design
------
* ``validate_path_segments`` rejects traversal sequences (``.`` / ``..``)
  at parse time -- before any path is constructed or written.
* ``is_anchored_path`` flags a root-, drive- or UNC-anchored path string the
  same way on every OS, before it is joined onto a base.
* ``ensure_path_within`` is the single predicate for filesystem
  containment -- resolves both paths and asserts via
  ``Path.is_relative_to``.
* ``filesystem_containment`` judges containment by directory identity
  under the file system's case rules (case and Unicode spellings of one
  directory agree); it reports, and leaves policy to the caller.
* ``safe_rmtree`` wraps ``robust_rmtree`` with an ``ensure_path_within``
  check so callers get a drop-in replacement.
* ``PathTraversalError`` is a ``ValueError`` subclass for clear error
  semantics and easy ``except`` targeting.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import threading
import urllib.parse as _up
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import BinaryIO

from .file_ops import robust_rmtree
from .paths import is_within, relative_posix, relative_to
from .realpath import proven_link_free, resolve_path
from .user_link_policy import (
    APM_OWN_STATE_NAMES,
    USER_LINK_ROOTS,
    package_source_reached,
    unresolved_link_refusal,
)


class PathTraversalError(ValueError):
    """Raised when a computed path escapes its expected base directory."""


# The -g link allowance lives in user_link_policy, shared with deletion (S113).
_USER_LINK_ROOTS = USER_LINK_ROOTS


@contextlib.contextmanager
def following_user_links(roots: Iterable[Path]) -> Iterator[None]:
    """Write through the links the user owns under *roots* for one user-scope command.

    A dotfiles-managed ``~/.claude`` or ``~/.cursor``, or a link inside such a
    root, is followed by the link walk and containment checks; the link is
    never replaced or deleted. Windows keeps the existing refusal.
    """
    active = () if os.name == "nt" else tuple(os.path.abspath(root) for root in roots)
    token = _USER_LINK_ROOTS.set(active)
    try:
        yield
    finally:
        _USER_LINK_ROOTS.reset(token)


def user_link_policy_active() -> bool:
    """Whether the running command is user scope (``-g``) and writes through user links."""
    return bool(_USER_LINK_ROOTS.get())


def _owner_uid(path: str, *, follow: bool) -> int:
    """The uid owning *path*; ``APM_TEST_FOREIGN_OWNED`` fakes a foreign owner in tests."""
    return _owner_of(path, os.stat(path) if follow else os.lstat(path))


def _owner_of(path: str, info: os.stat_result) -> int:
    """The uid in *info*, the stat of *path*, through the test-only foreign-owner seam."""
    # TEST-ONLY seam (QL R117): it can only make a path look foreign, so a set
    # variable fails safe (more refusals, never fewer). A real chown cell runs
    # on Linux CI (test_user_scope_install_refuses_a_target_chowned_to_nobody).
    faked = os.environ.get("APM_TEST_FOREIGN_OWNED")
    if faked and any(
        path == root or path.startswith(root.rstrip(os.sep) + os.sep)
        for root in faked.split(os.pathsep)
        if root
    ):
        return -1  # no process runs as uid -1, so the seam can only deny
    return info.st_uid


def _expansion_links_owned(path: str, uid: int, budget: list[int]) -> bool:
    """Whether every link on *path*, a link target's directory, is the user's or root's.

    Each link met is followed recursively, within the shared hop *budget*.
    Root-owned links (``/var``, ``/tmp`` on macOS) are trusted system links.
    """
    parts = Path(path).parts
    if not parts:
        return True
    current = parts[0]
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            current = os.path.dirname(os.path.realpath(current))
            continue
        current = os.path.join(current, part)
        if not os.path.islink(current):
            continue
        budget[0] -= 1
        if budget[0] < 0 or _owner_uid(current, follow=False) not in (uid, 0):
            return False
        target = os.path.join(os.path.dirname(current), os.readlink(current))
        if not _expansion_links_owned(target, uid, budget):
            return False
        current = os.path.realpath(current)
    return True


def _link_verdict(name: str, text: str, key: tuple, compute, *, refused: bool) -> bool:
    """The one fill of a link verdict judged under *key*, the :func:`_link_identity` of *text*.

    Concurrent workers asking about one link share one judgement. The verdict
    is kept, and handed to the workers that waited on it, only when a second
    identity read after judging still equals *key* and no link verdict
    re-checked inside this judgement failed; otherwise the caller and every
    waiter get *refused* (the refusing answer of this check) and nothing is
    kept. Cost: one extra lstat, readlink and stat per judged link, and one
    list append and pop.
    """
    from apm_cli.core.invocation_memo import fill_per_invocation

    fill = {"clean": True, "text": text, "key": key}

    def judge() -> bool:
        open_fills = _open_link_fills()
        open_fills.append(fill)
        try:
            return compute()
        finally:
            open_fills.pop()

    def confirm(_verdict: bool) -> tuple[bool, bool]:
        confirmed = fill["clean"] and _link_identity(text) == key
        if not confirmed:
            _judged_another_link()  # the enclosing judgements used this one
        return confirmed, refused

    return fill_per_invocation(name, key, judge, confirm=confirm)


_LINK_FILLS = threading.local()


def _judged_another_link() -> None:
    """A judgement saw a link other than the one keyed: no open verdict fill may be kept."""
    for fill in _open_link_fills():
        fill["clean"] = False


def _judging_key(text: str) -> tuple | None:
    """The key an open fill on this thread judges *text* under, so a nested verdict
    on the same link reuses it instead of reading the identity again."""
    for fill in reversed(_open_link_fills()):
        if fill["text"] == text:
            return fill["key"]
    return None


def _open_link_fills() -> list[dict]:
    """The link verdict fills this thread is judging, outermost first."""
    fills = getattr(_LINK_FILLS, "open", None)
    if fills is None:
        fills = _LINK_FILLS.open = []
    return fills


def user_owned_link(link: Path) -> bool:
    """Whether the current user owns *link*, every link it chains through and its target.

    The one owner check of a user-scope write through a link (#5578): each
    link hop, the final target and, for a regular file replaced atomically,
    the directory holding it must belong to ``getuid()``. The target must be
    a directory or a regular file; anything foreign or special is refused.
    Judged once per link per command.
    """
    text = os.path.abspath(link)
    key = _judging_key(text) or _link_identity(text)
    if key is None:
        return _user_owned_link(link)
    return _user_owned_link_keyed(link, key)


def _link_identity(text: str) -> tuple | None:
    """The per-command memo key of a link verdict, or ``None`` when it cannot be read.

    The link's own identity and readlink target, and the final target's
    identity and owner (one ``stat``): a link replaced or re-pointed
    mid-command, any hop of its chain moved to another target, or a final
    target whose inode now belongs to another owner, is judged afresh. One lstat, one
    readlink and one stat, instead of a realpath walk of the target per ask.
    """
    try:
        info = os.lstat(text)
        pointed = os.readlink(text) if S_ISLNK(info.st_mode) else None
        final = os.stat(text)
        hops = _hop_identities(text, pointed)
    except OSError:
        return None
    identity = (info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns, pointed)
    return (text, identity, (final.st_dev, final.st_ino, final.st_mode, final.st_uid), hops)


def _hop_identities(text: str, pointed: str | None) -> tuple:
    """Each further link of *text*'s chain, as (dev, ino, ctime_ns, readlink) (R-198u).

    A verdict keyed on these is about this exact chain: an intermediate hop
    that changes while it is judged no longer matches. One ``readlink``
    ends the chain (no stat); one ``lstat`` per further hop.
    """
    hops: list[tuple] = []
    current = text
    while pointed is not None and len(hops) < 40:
        current = os.path.join(os.path.dirname(current), pointed)
        try:
            pointed = os.readlink(current)
        except OSError as exc:
            if exc.errno == errno.EINVAL:
                break  # not a link: the chain ends here, no stat spent
            raise
        info = os.lstat(current)
        hops.append((info.st_dev, info.st_ino, info.st_ctime_ns, pointed))
    return tuple(hops)


def _user_owned_link(link: Path, key: tuple | None = None) -> bool:
    """Whether the user owns *link*'s chain and target, judged from one walk of it.

    With *key* (the :func:`_link_identity` the verdict is keyed on), every
    ``lstat`` and ``readlink`` of the chain and the final ``stat`` this walk
    makes must describe that same chain: a link seen changed while it is judged
    refuses, and no enclosing verdict is kept (:func:`_judged_another_link`).
    One ``lstat`` per hop serves both the owner check and the identity.
    """
    getuid = getattr(os, "getuid", None)
    uid = getuid() if getuid else None
    current = os.path.abspath(link)
    budget = [40]
    walked: list[tuple] = []
    final = None
    try:
        allowed = _walk_owned_chain(current, uid, budget, walked)
        if allowed is None:
            real = os.path.realpath(link)
            final = os.stat(real)
            allowed = _owned_final(real, final, uid)
    except OSError:
        allowed = False
    if key is not None and not _walk_matches(key, walked, final):
        _judged_another_link()
        return False
    return allowed


def _walk_owned_chain(
    current: str, uid: int | None, budget: list[int], walked: list
) -> bool | None:
    """Walk the link chain from *current*: ``False`` when a hop is refused, else ``None``.

    Records each hop's ``lstat`` and ``readlink`` in *walked* for the identity check.
    """
    for _ in range(40):
        info = os.lstat(current)
        pointed = os.readlink(current) if S_ISLNK(info.st_mode) else None
        walked.append((info, pointed))
        if uid is not None and _owner_of(current, info) != uid:
            return False
        if pointed is None:
            return None
        current = os.path.join(os.path.dirname(current), pointed)
        # A hop's target may route through further links (a "bridge" directory).
        if uid is not None and not _expansion_links_owned(os.path.dirname(current), uid, budget):
            return False
    return False


def _owned_final(real: str, final: os.stat_result, uid: int | None) -> bool:
    """Whether the chain's final target *real* (stat *final*) is the user's directory or file."""
    if uid is not None and _owner_of(real, final) != uid:
        return False
    if S_ISDIR(final.st_mode):
        return True
    if not S_ISREG(final.st_mode):
        return False
    return uid is None or _owner_uid(os.path.dirname(real), follow=True) == uid


def _walk_matches(key: tuple, walked: list, final: os.stat_result | None) -> bool:
    """Whether a walk's observations describe the chain *key* names.

    A walk that stopped early (a refused hop) must agree with *key* as far as it
    went; a complete walk must see exactly *key*'s hops and final target.
    """
    _, first, judged_final, hops = key
    if not walked:
        return final is None
    info, pointed = walked[0]
    if (info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns, pointed) != first:
        return False
    seen = tuple(
        (info.st_dev, info.st_ino, info.st_ctime_ns, pointed)
        for info, pointed in walked[1:]
        if pointed is not None
    )
    if final is None:
        return seen == hops[: len(seen)]
    return (
        seen == hops and (final.st_dev, final.st_ino, final.st_mode, final.st_uid) == judged_final
    )


def _on_root_path(text: str, roots: Iterable[str], home: str | None = None) -> bool:
    """Whether the absolute *text* is a root, below one, or between HOME and one (R193).

    *home* is :func:`_home_prefix` as the caller read it for this call (a walk
    reads HOME once, not once per component and root); read here otherwise.
    """
    for root in roots:
        stem = root.rstrip(os.sep)
        if text == root or text.startswith(stem + os.sep):
            return True
        if stem.startswith(text.rstrip(os.sep) + os.sep):
            if home is None:
                home = _home_prefix()
            if text.startswith(home):
                return True
    return False


def _home_prefix() -> str:
    """HOME, absolute, with one trailing separator: the prefix of every path strictly below it."""
    return os.path.abspath(Path.home()).rstrip(os.sep) + os.sep


def followed_user_link(link: Path) -> bool:
    """Whether *link* is one a user-scope command writes through (#5578).

    It lies at or below an active harness root, or between HOME and one (a
    dotfiles ``~/.config`` above ``~/.config/opencode``, R193), and
    :func:`user_owned_link` holds: the user owns the link, every hop and the target, which is a
    directory or a regular file. A dangling link, a loop, a FIFO, a device or
    anything another user owns is never followed, so it stays refused.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return False
    text = os.path.abspath(link)
    if not _on_root_path(text, roots):
        return False
    if os.path.basename(text) in APM_OWN_STATE_NAMES:
        return False
    key = _link_identity(text)

    def verdict() -> bool:
        # One identity read: the nested verdicts inherit this fill's key (_judging_key).
        return user_owned_link(Path(text)) and not _reaches_apm_or_package_source(text)

    if key is None:
        return verdict()
    return _link_verdict("path-security-followed-user-link", text, key, verdict, refused=False)


def owned_link_target(link: Path) -> Path | None:
    """The file or directory a ``-g`` write reaches through *link*, or ``None`` (#5578).

    As :func:`followed_user_link` judges it without an active command: the
    user owns the link, every hop and the target, and it reaches no APM or
    package tree. Used to replay a journaled write through the same link.
    """
    text = os.path.abspath(link)
    if not user_owned_link(Path(text)) or _reaches_apm_or_package_source(text):
        return None
    return Path(os.path.realpath(text))


# What a write through a link calls with ``dir_fd`` (``os.replace`` is renameat,
# listed as ``rename``). Read per call by name, so a wrapped ``os.open`` still
# counts. Without all of them a followed link is refused; other writes are not.
_SITE_DIR_FD_CALLS = frozenset({"open", "stat", "rename", "link", "unlink"})


def publish_sites_supported() -> bool:
    """Whether a write through a link can be bound to an open directory here."""
    if os.name == "nt" or not hasattr(os, "getuid") or not hasattr(os, "fchmod"):
        return False
    if not (getattr(os, "O_DIRECTORY", 0) and getattr(os, "O_NOFOLLOW", 0)):
        return False
    names = {getattr(call, "__name__", "") for call in os.supports_dir_fd}
    nofollow = {getattr(call, "__name__", "") for call in os.supports_follow_symlinks}
    return names >= _SITE_DIR_FD_CALLS and "stat" in nofollow


class PublishSite:
    """The directory of the file a link's verdict judged, held open (#5578).

    *dir_fd* is that directory, opened after the verdict and checked against
    it: the entry *name* in it is the judged regular file (device, inode) and
    the directory belongs to the current user. A writer stages, re-checks and
    renames through *dir_fd*, so the bytes land in that directory whatever any
    path on the link's route names by then. *target* is the file's real path
    when it was bound, for the journal and for messages. Close it after use.
    """

    __slots__ = ("_holders", "dir_fd", "identity", "link", "name", "target")

    def __init__(self, dir_fd: int, name: str, target: Path, identity: tuple, link: str) -> None:
        self.dir_fd, self.name, self.target = dir_fd, name, target
        self.identity, self.link = identity, link
        self._holders = 1

    def borrow(self) -> PublishSite:
        """This same site for one more holder; each holder closes it once."""
        self._holders += 1
        return self

    def rebind(self, identity: tuple) -> None:
        """The judged entry is now the file this site's own write published there."""
        self.identity = identity

    def holds_judged(self) -> bool:
        """Whether *name* in the held directory is still the judged regular file."""
        try:
            entry = os.stat(self.name, dir_fd=self.dir_fd, follow_symlinks=False)
        except OSError:
            return False
        return S_ISREG(entry.st_mode) and (entry.st_dev, entry.st_ino) == self.identity

    def refusal(self) -> OSError:
        """The error a writer raises when the held entry is no longer the judged file."""
        return _changed_link_refusal(self.link)

    def close(self) -> None:
        self._holders -= 1
        if self._holders == 0:
            with contextlib.suppress(OSError):
                os.close(self.dir_fd)

    def __enter__(self) -> PublishSite:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def open_publish_site(link: Path, *, followed: bool = True) -> PublishSite:
    """Judge *link* and bind the write through it to the judged file's directory.

    *followed*: judged as :func:`followed_user_link` (an active ``-g`` command);
    otherwise as :func:`owned_link_target` (replay and hook cleanup, no roots).
    The verdict's key names the final file; its real path's directory is then
    opened and must hold that very file, owned by the current user. A link
    that changes in between (an editor replacing the file) is judged once
    more; still not the judged file, or refused, raises ``OSError`` naming
    the link. Where descriptors cannot pin the write, a link is refused.
    Cost: one directory open, one ``fstat``, one ``fstatat`` and a close per
    followed link write, on top of the (memoized) verdict.
    """
    text = os.path.abspath(link)
    if not publish_sites_supported():
        raise OSError(
            f"Refusing to replace the link {_shown_link(text)}: this platform cannot hold the "
            "link's directory open while writing. Replace the link with a regular file, then retry."
        )
    for _attempt in range(2):
        allowed, key = _site_verdict(text, followed=followed)
        if not allowed:
            if key is not None and _link_identity(text) != key:
                continue  # it changed while it was judged: judge it again
            raise _not_owned_refusal(text)
        if key is None or not S_ISREG(key[2][2]):
            raise _not_regular_refusal(text)
        site = _bound_site(text, key)
        if site is not None:
            return site
    raise _changed_link_refusal(text)


def _site_verdict(text: str, *, followed: bool) -> tuple[bool, tuple | None]:
    """(the verdict on the link at *text*, the :func:`_link_identity` it judged)."""
    if followed:
        roots = _USER_LINK_ROOTS.get()
        if not roots or not _on_root_path(text, roots):
            return False, None
        return _judged_link(text, roots)
    key = _link_identity(text)
    if key is None:
        return False, None
    allowed = _user_owned_link_keyed(Path(text), key) and not _reaches_apm_or_package_source(
        text, key
    )
    return allowed and _link_identity(text) == key, key


def _bound_site(text: str, key: tuple) -> PublishSite | None:
    """Open the directory of *text*'s real path; ``None`` unless it holds *key*'s file."""
    real = os.path.realpath(text)
    parent, name = os.path.split(real)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(parent or os.sep, flags)
    except OSError:
        return None
    site = PublishSite(fd, name, Path(real), key[2][:2], text)
    try:
        if site.holds_judged() and os.fstat(fd).st_uid == os.getuid():
            return site
    except OSError:
        pass
    site.close()
    return None


def _shown_link(text: str) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        return printable_ascii_text(f"{text} -> {os.readlink(text)}")
    except OSError:
        return printable_ascii_text(text)


def _not_owned_refusal(text: str) -> OSError:
    from apm_cli.core.remediation import LINK_NOT_FOLLOWED_REMEDY

    return OSError(
        f"Refusing to replace the link {_shown_link(text)}: -g writes through only links you "
        f"own under a harness root. {LINK_NOT_FOLLOWED_REMEDY}"
    )


def _not_regular_refusal(text: str) -> OSError:
    return OSError(
        f"Refusing to replace the link {_shown_link(text)}: it does not resolve to a regular "
        "file. Point it at a file or remove it, then retry."
    )


def _changed_link_refusal(text: str) -> OSError:
    return OSError(
        f"Refusing to replace the link {_shown_link(text)}: it changed while it was being "
        "written through, so nothing was written. Retry."
    )


def _reaches_apm_or_package_source(link: str, key: tuple | None = None) -> bool:
    """Whether *link* resolves into APM's home or cache, an ``apm_modules`` tree or a package.

    v0.39.2 refused every such link; ``-g`` write-through must never put
    deployed files into a package's source or APM's own trees (#5648). A
    package is any directory below HOME (HOME itself excluded: a project may
    be rooted there) that holds an ``apm.yml``.
    """
    if key is None:
        key = _judging_key(link) or _link_identity(link)
    if key is None:
        return _apm_or_package_source(link)
    return _link_verdict(
        "path-security-apm-source",
        link,
        key,
        lambda: _apm_or_package_source(link, key),
        refused=True,
    )


def _apm_or_package_source(link: str, key: tuple | None = None) -> bool:
    """With *key*, the target judged must be the final target *key* names, else True (refuse)."""
    from apm_cli.core.scope import get_apm_home

    real = os.path.realpath(link)
    if key is not None:
        try:
            final = os.stat(real)
        except OSError:
            final = None
        if final is None or (final.st_dev, final.st_ino, final.st_mode, final.st_uid) != key[2]:
            _judged_another_link()
            return True
    guarded = [os.path.realpath(get_apm_home())]
    try:
        from apm_cli.cache.paths import get_cache_root

        guarded.append(os.path.realpath(get_cache_root(ensure=False)))
    except Exception:
        return True  # the cache cannot be located: never follow (fail closed)
    if any(real == root or real.startswith(root.rstrip(os.sep) + os.sep) for root in guarded):
        return True
    return package_source_reached(real) is not None


def package_link_reached(path: Path) -> tuple[Path, Path] | None:
    """``(link, package file)`` when a ``-g`` link on *path* resolves into a package (#7259)."""
    link = foreign_user_link(path)
    found = package_source_reached(str(link)) if link is not None else None
    return (link, found) if found is not None and found.name != "apm_modules" else None


def foreign_user_link(path: Path) -> Path | None:
    """The first link on *path* that a ``-g`` write must not follow, or ``None``.

    The one owner for every ``-g`` write and directory, compile included
    (#5578): each link between HOME and *path* is judged, not only those under
    a harness root, so a foreign ``~/.config`` above ``~/.config/opencode``
    is refused too. Under a root a link must be :func:`followed_user_link`;
    above one, :func:`user_owned_link`. ``None`` outside a user-scope command.
    A write that resolves its destination first would never meet the link
    again, so every ``-g`` write asks here with the path as configured, at
    write time: one ``lstat`` per component under HOME, so a component
    flipped into a link after planning is still met. Only the verdict on a
    link is memoized per command, keyed by its identity and target
    (:func:`user_owned_link`), so a retargeted link is judged afresh.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return None
    current = Path(os.path.abspath(path))
    return _walk_foreign_link(current, roots, _home_prefix())


def _walk_foreign_link(current: Path, roots: tuple[str, ...], home: str) -> Path | None:
    """:func:`foreign_user_link`'s walk: one ``lstat`` per component under HOME."""
    for candidate in reversed((current, *current.parents)):
        text = str(candidate)
        on_root_path = _on_root_path(text, roots, home)
        if not on_root_path and not text.startswith(home):
            continue
        try:
            info = os.lstat(text)
        except OSError:
            return None  # the walk stops at the first missing component
        if S_ISLNK(info.st_mode) and not (
            followed_user_link(candidate) if on_root_path else user_owned_link(candidate)
        ):
            return candidate
    return None


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)


def pinned_deletes_supported() -> bool:
    """Posix only: Windows has no dir_fd, so its deletes keep the per-delete walk."""
    return (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and {"open", "stat", "unlink", "rmdir"} <= {fn.__name__ for fn in os.supports_dir_fd}
    )


_PINNED_DIR_CAP = 32


class PinnedDirs:
    """Directory descriptors a ``-g`` delete batch holds, each reached by a no-follow descent (R-198u).

    :func:`foreign_user_link` walks HOME-to-path on every delete. Here that walk
    is done once per directory, by ``openat(O_NOFOLLOW)`` from the filesystem
    root, giving each link on the way the walk's own verdict (followed or user
    owned, else refused), and the descriptor is held: every delete in the batch
    is made relative to the directory that was verified. The final component
    gets the walk's verdict at delete time. Cost: one ``openat`` per new
    directory and one ``lstat`` per delete, no per-component ``lstat``. Close
    every descriptor with :meth:`close`.
    """

    def __init__(self, root: Path | None = None) -> None:
        self._fds: dict[str, int] = {}
        # Project scope: the deploy root, at and above which links are followed
        # as configured; below it no link is (A2).
        self._root = os.path.abspath(root) if root is not None else None

    def close(self) -> None:
        fds, self._fds = self._fds, {}
        for fd in fds.values():
            with contextlib.suppress(OSError):
                os.close(fd)

    def parent_fd(self, path: Path) -> tuple[int, str] | None:
        """(descriptor of *path*'s directory, final name), or ``None`` to use the path walk.

        Raises :class:`PathTraversalError` for a foreign link on the way, the
        refusal :func:`refuse_foreign_user_link` gives. ``None`` when a component
        is missing or not a directory, or a descriptor cannot be opened: the
        caller's path operation then fails or walks as before.
        """
        roots = _USER_LINK_ROOTS.get()
        absolute = os.path.abspath(path)
        directory, name = os.path.dirname(absolute), os.path.basename(absolute)
        if not name or not (roots or self._below_root(directory)):
            return None
        fd = self._descend(directory, roots)
        if fd is None:
            return None
        if os.fstat(fd).st_nlink == 0:
            # The verified directory is gone: the path walk judges what is there now.
            self._trim(os.path.dirname(directory))
            return None
        if roots and not self._final_present(fd, os.path.join(directory, name), name, roots):
            return None
        return fd, name

    def _below_root(self, text: str) -> bool:
        root = self._root
        return root is not None and _is_ancestor_or_self(root, text)

    def _descend(self, directory: str, roots: tuple[str, ...]) -> int | None:
        if len(self._fds) > _PINNED_DIR_CAP:
            self._trim(directory)
        chain: list[str] = []
        current = directory
        while current not in self._fds:
            parent = os.path.dirname(current)
            if parent == current:
                try:
                    self._fds[current] = os.open(current, _DIR_FLAGS)
                except OSError:
                    return None
                break
            chain.append(current)
            current = parent
        for candidate in reversed(chain):
            parent = self._fds[os.path.dirname(candidate)]
            if roots:
                fd = self._open_child(parent, candidate, roots)
            else:
                fd = self._open_project_child(parent, candidate)
            if fd is None:
                return None
            self._fds[candidate] = fd
        return self._fds[directory]

    def _open_project_child(self, parent: int, candidate: str) -> int | None:
        """Below the project deploy root no link is followed (A2): it is refused by name."""
        name = os.path.basename(candidate)
        root = self._root or ""
        if not (candidate != root and _is_ancestor_or_self(root, candidate)):
            try:
                return os.open(name, _DIR_FLAGS, dir_fd=parent)
            except OSError:
                return None
        try:
            return os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=parent)
        except OSError:
            pass
        try:
            info = os.lstat(name, dir_fd=parent)
        except OSError:
            return None
        if S_ISLNK(info.st_mode):
            rel = os.path.relpath(candidate, root).replace(os.sep, "/")
            refusal = PathTraversalError(symlinked_deploy_refusal(rel, Path(root)))
            refusal.link_rel = rel  # named once per command (cleanup.name_refused_link_once)
            raise refusal
        return None

    def _open_child(self, parent: int, candidate: str, roots: tuple[str, ...]) -> int | None:
        name = os.path.basename(candidate)
        try:
            return os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=parent)
        except OSError:
            pass
        pinned = preflight_link_fd(candidate)
        if pinned is not None:
            return pinned  # the directory the preflight judged, whatever the link names now
        try:
            info = os.lstat(name, dir_fd=parent)
        except OSError:
            return None  # missing: the path operation reports it
        if not S_ISLNK(info.st_mode):
            return None  # not a directory: the path operation reports it
        if _below_a_root(candidate, roots):
            # A delete goes through a harness root's own link (#5598), never through
            # a link below a root (S113): the directory it verified is the only one.
            raise _delete_link_refused(candidate)
        allowed, key = _judged_link(candidate, roots)
        if not allowed or (key is None and _judged_region(candidate, roots)):
            # A judged link whose identity cannot be read is never followed (fail closed).
            raise PathTraversalError(_foreign_link_refusal(Path(candidate)))
        try:
            fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
        except OSError:
            return None
        if key is not None and not _opened_is(fd, key):
            os.close(fd)
            raise PathTraversalError(_foreign_link_refusal(Path(candidate)))
        return fd

    def _final_present(self, fd: int, text: str, name: str, roots: tuple[str, ...]) -> bool:
        """Whether the final component is there, after the walk's verdict on a link."""
        try:
            info = os.lstat(name, dir_fd=fd)
        except OSError:
            return False  # missing: the path operation reports it, as after the walk
        if S_ISLNK(info.st_mode):
            _refuse_unjudged_link(text, roots)
        return True

    def _trim(self, keep_below: str) -> None:
        """Close every descriptor that is not *keep_below* or one of its ancestors."""
        for key in [k for k in self._fds if not _is_ancestor_or_self(k, keep_below)]:
            with contextlib.suppress(OSError):
                os.close(self._fds.pop(key))


def _delete_link_refused(candidate: str) -> PathTraversalError:
    """The one refusal naming a link a ``-g`` delete met below a harness root.

    ``link_rel`` carries the link HOME-relative, so a caller names it once per command.
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    home = os.path.abspath(Path.home())
    rel = relative_posix(Path(candidate), Path(home)) or candidate
    try:
        pointer = os.readlink(candidate)
    except OSError:
        pointer = "?"
    named = printable_ascii_text(f"{rel} -> {pointer}")
    refusal = PathTraversalError(
        f"Refusing to remove through the link {named}: replace it with a regular "
        "directory or remove it, then retry."
    )
    refusal.link_rel = rel
    return refusal


def _below_a_root(text: str, roots: tuple[str, ...]) -> bool:
    """Whether *text* lies strictly below a harness root, in HOME's spelling or its real one.

    The roots may be spelled through HOME's real path (``/private/var`` for ``/var``)
    while a delete path keeps HOME as configured: both spellings are compared.
    """
    spellings = {text}
    home, real = _home_spellings()
    if real != home and text.startswith(home + os.sep):
        spellings.add(real + text[len(home) :])
    return any(
        spelling.startswith(root.rstrip(os.sep) + os.sep)
        for spelling in spellings
        for root in roots
    )


def _home_spellings() -> tuple[str, str]:
    """HOME as configured and HOME's real path, resolved once per command."""
    from apm_cli.core.invocation_memo import invocation_memo

    home = os.path.abspath(Path.home()).rstrip(os.sep)
    memo = invocation_memo("path-security-home-spellings")
    if memo is not None and home in memo:
        return home, memo[home]
    real = os.path.realpath(home).rstrip(os.sep)
    if memo is not None:
        memo[home] = real
    return home, real


def _judged_region(text: str, roots: tuple[str, ...]) -> bool:
    """Whether the walk judges a link at *text*: on a root path or under HOME."""
    home = _home_prefix()
    return _on_root_path(text, roots, home) or text.startswith(home)


def _is_ancestor_or_self(candidate: str, directory: str) -> bool:
    return directory == candidate or directory.startswith(candidate.rstrip(os.sep) + os.sep)


def _refuse_unjudged_link(text: str, roots: tuple[str, ...]) -> None:
    """The walk's verdict on the link at *text*: raise unless followed or user owned."""
    if not _judged_link(text, roots)[0]:
        raise PathTraversalError(_foreign_link_refusal(Path(text)))


def _judged_link(text: str, roots: tuple[str, ...]) -> tuple[bool, tuple | None]:
    """(the walk's verdict on the link at *text*, the identity that verdict judged).

    One :func:`_link_identity` read keys the per-command verdict memo and is
    returned with it, so a caller that then opens the link can require the
    directory it opened to be the one judged (fstat), never a later target.
    ``None`` identity: outside HOME and every root path (not judged, as in the
    walk) or unreadable.
    """
    on_root_path = _on_root_path(text, roots)
    if not _judged_region(text, roots):
        return True, None
    key = _link_identity(text)
    link = Path(text)
    if on_root_path:
        if os.path.basename(text) in APM_OWN_STATE_NAMES:
            return False, key

        def verdict() -> bool:
            return _user_owned_link_keyed(link, key) and not _reaches_apm_or_package_source(
                text, key
            )

        name = "path-security-followed-user-link"
    else:

        def verdict() -> bool:
            return _user_owned_link(link, key)

        name = "path-security-user-owned-link"
    if key is None:
        return verdict(), None
    return _link_verdict(name, text, key, verdict, refused=False), key


def _user_owned_link_keyed(link: Path, key: tuple | None) -> bool:
    if key is None:
        return _user_owned_link(link)
    return _link_verdict(
        "path-security-user-owned-link",
        os.path.abspath(link),
        key,
        lambda: _user_owned_link(link, key),
        refused=False,
    )


def _opened_is(fd: int, key: tuple) -> bool:
    """Whether the directory open at *fd* is the final target *key* (:func:`_link_identity`) judged."""
    opened = os.fstat(fd)
    return (opened.st_dev, opened.st_ino) == key[2][:2]


def preflight_link_fd(candidate: str) -> int | None:
    """A duplicate of the descriptor a delete preflight pinned for the link *candidate*, or ``None``.

    The uninstall and prune ``-g`` preflight judges each user-owned link on a
    recorded path before any change and holds its target open (invocation
    memo ``preflight-link-pins``, absolute link path to descriptor): a later
    delete under that link lands in the directory judged then.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    pins = invocation_memo("preflight-link-pins")
    held = pins.get(os.path.abspath(candidate)) if pins else None
    if held is None:
        return None
    try:
        return os.dup(held)
    except OSError:
        return None


def refuse_foreign_user_link(path: Path) -> None:
    """Raise :class:`PathTraversalError` naming ``link -> target`` for :func:`foreign_user_link`."""
    link = foreign_user_link(path)
    if link is not None:
        raise PathTraversalError(_foreign_link_refusal(link))


def pin_user_links_before_changes(paths: Iterable[Path]) -> str | None:
    """Judge every link between HOME and each of *paths* before a command changes anything.

    R-5720-preflight: uninstall -g removes through the user-owned links install -g
    writes through. Each link is judged once (:func:`_judged_link`); a foreign one, or
    one whose target is no longer the directory its verdict judged, returns the one
    refusal naming it. A user-owned link's target directory is opened and held for the
    command (closed by :func:`close_preflight_link_pins` at the command boundary), so every
    later delete below it lands in that directory, even if the link changes
    mid-command (``preflight_link_fd``). ``None`` when nothing is refused.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return None
    pins = invocation_memo("preflight-link-pins")
    home = os.path.abspath(Path.home()).rstrip(os.sep) + os.sep
    seen: set[str] = set()
    listings: dict[str, tuple[frozenset[str], frozenset[str]] | None] = {}
    for path in paths:
        absolute = os.path.abspath(path)
        if not absolute.startswith(home):
            continue
        for candidate in reversed(Path(absolute).parents):
            text = str(candidate)
            if text in seen or not text.startswith(home):
                continue
            seen.add(text)
            if _within_a_root(str(candidate.parent)):
                # One scandir per parent, not one lstat per component (R-198u -g lstat bar).
                listing = _child_links(str(candidate.parent), listings)
                linked = (
                    None
                    if listing is None or candidate.name not in listing[0]
                    else (candidate.name in listing[1])
                )
            else:
                # Above every root (HOME): probe the NAMED component, never list the
                # directory, so an unrelated entry there changes nothing (#5838).
                linked = _named_link(text)
            if linked is None:
                break  # missing: nothing below it to remove through
            if not linked or (pins is not None and text in pins):
                continue
            allowed, key = _judged_link(text, roots)
            if not allowed or key is None:
                return unresolved_link_refusal(candidate) or _foreign_link_refusal(candidate)
            try:
                fd = os.open(text, _DIR_FLAGS)
            except OSError:
                continue  # a file link: the path gates judge it
            if not _opened_is(fd, key):
                os.close(fd)
                return _foreign_link_refusal(candidate)
            if pins is None or text in pins:
                os.close(fd)
                continue
            pins[text] = fd
            _PREFLIGHT_FDS.append(fd)
    return None


# Every held preflight descriptor, so the command boundary closes them even after
# the invocation memo that indexes them is gone.
_PREFLIGHT_FDS: list[int] = []


def _child_links(directory: str, listings: dict) -> tuple[frozenset[str], frozenset[str]] | None:
    """(every child name, the children that are links) of *directory*, listed once."""
    if directory not in listings:
        try:
            with os.scandir(directory) as entries:
                children = [(entry.name, entry.is_symlink()) for entry in entries]
        except OSError:
            listings[directory] = None
        else:
            listings[directory] = (
                frozenset(name for name, _ in children),
                frozenset(name for name, linked in children if linked),
            )
    return listings[directory]


def close_preflight_link_pins() -> None:
    """Close every descriptor :func:`pin_user_links_before_changes` held (command end)."""
    from apm_cli.core.invocation_memo import invocation_memo

    pins = invocation_memo("preflight-link-pins")
    if pins:
        pins.clear()
    while _PREFLIGHT_FDS:
        with contextlib.suppress(OSError):
            os.close(_PREFLIGHT_FDS.pop())


def link_below_root_refusal(root: Path, rel_paths: Iterable[str]) -> str | None:
    """The one refusal naming the first link below *root* on any recorded path, or ``None``.

    R-5720-preflight (project scope, A2): uninstall and prune judge the paths they
    remove before any change; a directory below the deploy root replaced by a link
    is named once, never per file and never after a change. One ``scandir`` per
    distinct parent directory, no per-component ``lstat``.
    """
    seen: set[str] = set()
    listings: dict = {}
    for rel in rel_paths:
        current = Path(root)
        for part in Path(rel).parts[:-1]:
            parent, current = current, current / part
            text = str(current)
            if text in seen:
                continue
            seen.add(text)
            listing = _child_links(str(parent), listings)
            if listing is None or part not in listing[0]:
                break
            if part not in listing[1]:
                continue
            from apm_cli.utils.diagnostics import printable_ascii_text

            shown = relative_posix(current, Path(root)) or text
            try:
                pointer = os.readlink(text)
            except OSError:
                pointer = "?"
            named = printable_ascii_text(f"{shown} -> {pointer}")
            return (
                f"Refusing to remove through the link {named}: replace it "
                "with a regular directory or remove it, then retry."
            )
    return None


def foreign_link_refusal(paths: Iterable[Path]) -> str | None:
    """The one refusal naming the first ``-g`` foreign link on any of *paths*, or ``None``.

    For a command that judges recorded paths before it changes anything
    (uninstall -g): the link is named once, as install names it.
    """
    for path in paths:
        link = foreign_user_link(path)
        if link is not None:
            return _foreign_link_refusal(link)
    return None


def _foreign_link_refusal(link: Path) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    found = package_source_reached(str(link))
    if found is not None and found.name != "apm_modules":
        return _package_link_refusal(link, found)
    try:
        shown = printable_ascii_text(f"{link} -> {os.readlink(link)}")
    except OSError:
        shown = printable_ascii_text(str(link))
    return (
        f"Refusing to write through the link {shown}: -g writes through only links "
        "you own whose target and directory are yours. Replace the link, then retry."
    )


def user_link_logical_path(path: Path) -> Path | None:
    """*path* resolved up to the first followed user link, spelled as written after it (#5578).

    Lockfile rows and hook commands keep naming the path the user configured
    (``~/.claude/...``), not the link's target, so they stay valid when the
    dotfiles move. ``None`` when no followed link lies on *path*.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return None
    return _logical_name(os.path.abspath(path), roots)


def _logical_name(text: str, roots: tuple[str, ...]) -> Path | None:
    """:func:`user_link_logical_path` of the absolute *text*, memoized per path.

    Only a link on a root's path (at or below it, or between HOME and it) is
    ever followed, so the walk stops there, and a path inherits its
    directory's spelling (cost: one listing per directory per command, not a
    stat per component per file). A name is not
    a write decision: every write still checks its own path (TOCTOU).
    """
    if not _on_root_path(text, roots):
        return None
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("path-security-logical-name")
    if memo is not None and text in memo:
        return memo[text]
    parent, name = os.path.split(text)
    above = _logical_name(parent, roots) if parent != text else None
    if above is not None:
        result = above / name
    elif _names_link(text) and followed_user_link(Path(text)):
        result = _strip_extended_prefix(resolve_path(Path(parent))) / name
    else:
        result = None
    if memo is not None:
        memo[text] = result
    return result


def _names_link(text: str) -> bool:
    """Whether *text* is a link, from one listing of its directory per command.

    A directory above every user-link root (HOME, ``~/.config``) is never listed:
    its named entry is probed alone (:func:`_named_link`), so entries the command
    never names cannot enter its reads (#5838). At or below a root, one listing
    per directory stays cheaper than one ``lstat`` per file (R198).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    parent, name = os.path.split(text)
    if not _within_a_root(parent):
        return bool(_named_link(text))
    memo = invocation_memo("path-security-directory-links")
    if memo is None:
        return os.path.islink(text)
    if parent not in memo:
        try:
            with os.scandir(parent) as entries:
                memo[parent] = frozenset(e.name for e in entries if e.is_symlink())
        except FileNotFoundError:
            memo[parent] = frozenset()
        except OSError:
            memo[parent] = None  # unlistable: ask the path itself
    links = memo[parent]
    return os.path.islink(text) if links is None else name in links


def _within_a_root(directory: str) -> bool:
    """Whether *directory* is a user-link root or lies below one."""
    for root in _USER_LINK_ROOTS.get() or ():
        base = os.path.abspath(root)
        if directory == base or directory.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def _named_link(text: str) -> bool | None:
    """Whether the named entry *text* is a link, None when it is missing or unreadable.

    One ``lstat`` of the name itself, memoized per command: its directory is never
    listed, so entries a command never names (a user's HOME) never enter its reads.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("path-security-named-links")
    if memo is not None and text in memo:
        return memo[text]
    try:
        linked: bool | None = stat.S_ISLNK(os.lstat(text).st_mode)
    except OSError:
        linked = None
    if memo is not None:
        memo[text] = linked
    return linked


def forget_named(path: object = None) -> None:
    """Drop the named probes APM's own change at *path* may have changed (AUD D0a).

    Called by the write seam after every write, mkdir and unlink, and by
    ``release_held`` before every rename, delete and link creation. A created
    directory may bring its missing parents with it, and a removed one takes its
    children: the path and its descendants are re-probed, and so is an ancestor
    probed as absent. An ancestor probed as present keeps its answer: a change
    below an existing entry cannot make that entry a link. ``None`` drops every
    probe.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("path-security-named-links")
    if not memo:
        return
    try:
        text = os.path.abspath(os.fspath(path))  # type: ignore[arg-type]
    except TypeError:
        memo.clear()
        return
    for key in [
        k
        for k, linked in memo.items()
        if k == text
        or k.startswith(text + os.sep)
        or (linked is None and text.startswith(k + os.sep))
    ]:
        del memo[key]


def escapes_through_user_link(path: Path, resolved: Path, resolved_base: Path) -> bool:
    """Whether *path* leaves *resolved_base* only through a link the user owns (#5578).

    Some followed link on *path* must have its directory resolve under
    *resolved_base* (an outer link anchors a nested chain), and *resolved* must
    stay inside the deepest followed link's own target. A path that leaves the base
    first (a package reference climbing into ``~/.claude``) is never admitted.
    Consulted only after a containment check fails, so the common path pays
    nothing.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return False
    current = Path(os.path.abspath(path))
    base = _strip_extended_prefix(resolved_base)
    target = None
    for candidate in (current, *current.parents):
        if not (candidate.is_symlink() and followed_user_link(candidate)):
            continue
        if target is None:
            target = _strip_extended_prefix(resolve_path(candidate))
        # A nested dotfiles chain (~/.claude -> dotfiles, an inner link below it) is
        # anchored at the deepest followed link whose directory sits inside the base;
        # an inner link reached only through an outer one is checked at that outer one.
        if is_within(_strip_extended_prefix(resolve_path(candidate.parent)), base):
            return is_within(_strip_extended_prefix(resolved), target)
    return False


def refuse_unusable_link(root: Path, root_dir: str, target: str) -> None:
    """Refuse a target root link that resolves to nothing, or a looping merged hook config.

    Raises :class:`SymlinkedDeployError`, naming the link once with what is
    wrong and the way out (#5648); a link that works is left to the link policy.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(target)
    candidates = [root_dir] + ([f"{root_dir}/{config.config_filename}"] if config else [])
    for index, rel in enumerate(candidates):
        path = Path(root) / rel
        if os.path.islink(path) and (_loops(path) or (index == 0 and not path.exists())):
            raise SymlinkedDeployError(rel, root)


def _loops(path: Path) -> bool:
    try:
        os.stat(path)
    except OSError as exc:
        return exc.errno == errno.ELOOP
    return False


#: Windows ``readlink`` returns an extended-length ``\\?\`` prefix a refusal strips;
#: on POSIX the same text is a legal file name and is shown as written (#5657).
_WINDOWS_READLINK = os.name == "nt"


def symlinked_deploy_refusal(link: str, root: Path | None = None) -> str:
    """The one refusal for a deploy reached through a linked directory (#5174, #5287).

    *link* is repository- or user-controlled: it is shown as printable ASCII (#5215).
    When *root* is provided and ``root / link`` is readable via ``os.readlink``,
    the link is rendered as ``<link> -> <target>`` (#5657).
    A ``-g`` link into an APM package (*link* below *root*) names the package's
    ``apm.yml`` and the two ways out (#5648, R153).
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    shown = printable_ascii_text(link)
    shown_with_target = shown
    if root is not None:
        try:
            target = os.readlink(Path(root) / link)
        except OSError:
            target = None
        if target is not None:
            # Only Windows readlink adds the prefix; on POSIX it is part of a name.
            shown_target = strip_extended_prefix_text(target) if _WINDOWS_READLINK else target
            shown_with_target = printable_ascii_text(f"{link} -> {shown_target}")
    remedy = "Replace the symlink with a regular directory or remove it, then retry."
    found = (
        package_source_reached(os.path.join(root, link))
        if root and _USER_LINK_ROOTS.get()
        else None
    )
    if root is not None and _loops(Path(root) / link):
        remedy = (
            "It is a symlink loop: point it at a real directory or file, or remove it, then retry."
        )
    elif found is not None and found.name != "apm_modules":  # R153: a package manifest
        return _package_link_refusal(Path(root) / link, found)
    return f"Refusing deployment through a symlinked path component: {shown_with_target}. {remedy}"


def _package_link_refusal(link: Path, found: Path) -> str:
    """The one refusal for a ``-g`` link into a package, whichever guard meets it first
    (#5648, R153, #7259): the link and its target in full, the package, the way out."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        shown = printable_ascii_text(f"{link} -> {os.readlink(link)}")
    except OSError:
        shown = printable_ascii_text(str(link))
    article = "an" if found.name[:1] in "aeiou" else "a"
    return (
        f"Refusing to write through the link {shown}. It resolves into the APM package at "
        f"{printable_ascii_text(str(found))}: point {printable_ascii_text(str(link))} at a "
        f"directory without {article} {found.name}, or install at project scope (without -g)."
    )


class SymlinkedDeployError(PathTraversalError):
    """A deploy path crosses a symlinked directory; *link* is relative to its root."""

    def __init__(self, link: str, root: Path | None = None) -> None:
        super().__init__(symlinked_deploy_refusal(link, root))
        self.link = link


def decode_url_path_segments(
    raw_path: str,
    *,
    context: str = "URL path",
) -> tuple[str, ...]:
    """Strictly decode safe URL path segments without changing URL structure.

    Callers must parse a URL before passing its ``path`` component here.  The
    returned values are decoded identity material; callers retain ``raw_path``
    when they need to render or transport the original encoded URL.

    A literal ``/`` separates segments.  Percent escapes are validated before
    decoding, decoded as strict UTF-8, and may not introduce separators,
    traversal names, empty values, or another percent escape.  Rejecting a
    residual percent escape prevents multi-encoded traversal and separator
    payloads from being accepted after a bounded number of decode passes.
    """
    _, decoded_segments = parse_url_path_segments(raw_path, context=context)
    return decoded_segments


def parse_url_path_segments(
    raw_path: str,
    *,
    context: str = "URL path",
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return validated raw and decoded URL path segments.

    The raw segments retain their encoded presentation for URL transport. The
    decoded segments are suitable only for provider identities that require
    decoded values, such as Azure DevOps organization and project names.
    """
    if not isinstance(raw_path, str):
        raise PathTraversalError(f"Invalid {context}: URL path must be a string")

    path = raw_path[1:] if raw_path.startswith("/") else raw_path
    if not path:
        raise PathTraversalError(f"Invalid {context}: path segments must not be empty")

    raw_segments = tuple(path.split("/"))
    decoded_segments: list[str] = []
    for raw_segment in raw_segments:
        if not raw_segment:
            raise PathTraversalError(f"Invalid {context}: path segments must not be empty")
        if "\\" in raw_segment:
            raise PathTraversalError(
                f"Invalid {context}: path segments must not contain path separators"
            )
        index = 0
        while index < len(raw_segment):
            character = raw_segment[index]
            if ord(character) < 0x21 or ord(character) > 0x7E:
                raise PathTraversalError(
                    f"Invalid {context}: path segments must use percent-encoded UTF-8 bytes"
                )
            if character == "%":
                if (
                    index + 2 >= len(raw_segment)
                    or raw_segment[index + 1] not in "0123456789abcdefABCDEF"
                    or raw_segment[index + 2] not in "0123456789abcdefABCDEF"
                ):
                    raise PathTraversalError(f"Invalid {context}: malformed percent-encoding")
                index += 3
            else:
                index += 1
        try:
            decoded = _up.unquote_to_bytes(raw_segment).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PathTraversalError(
                f"Invalid {context}: percent-encoding must be valid UTF-8"
            ) from exc
        if not decoded:
            raise PathTraversalError(f"Invalid {context}: path segments must not be empty")
        if any(ord(character) < 0x20 or ord(character) == 0x7F for character in decoded):
            raise PathTraversalError(
                f"Invalid {context}: percent-encoding must not decode to control characters"
            )
        if "%" in decoded:
            raise PathTraversalError(f"Invalid {context}: residual percent-encoding is not allowed")
        if "/" in decoded or "\\" in decoded:
            raise PathTraversalError(
                f"Invalid {context}: percent-encoding must not decode to a path separator"
            )
        if decoded in {".", ".."}:
            raise PathTraversalError(
                f"Invalid {context}: segment '{raw_segment}' is a traversal sequence"
            )
        decoded_segments.append(decoded)
    return raw_segments, tuple(decoded_segments)


def validate_path_segments(
    path_str: str,
    *,
    context: str = "path",
    reject_empty: bool = False,
    allow_current_dir: bool = False,
    reject_all_dots: bool = False,
) -> None:
    """Reject path strings containing traversal sequences.

    Normalises backslashes to forward slashes, splits on ``/``, and
    rejects any segment that is ``.`` or ``..``.  Optionally rejects
    empty segments (from ``//`` or trailing ``/``).

    Parameters
    ----------
    path_str : str
        Path-like string to validate (repo URL, virtual path, etc.).
    context : str
        Human-readable label for error messages.
    reject_empty : bool
        If *True*, also reject empty segments.
    allow_current_dir : bool
        If *True*, ``.`` segments are accepted (e.g. for shell command
        strings like ``./bin/my-server`` where "here" is meaningful).
        ``..`` is still rejected.  Defaults to *False* so the strict
        rule applies to the dependency / virtual-path call sites.
    reject_all_dots : bool
        If *True*, also reject segments made only of dots (``...``).
        Windows drops trailing dots from names, so such a segment would
        alias its parent directory on disk.

    Raises
    ------
    PathTraversalError
        If any segment fails validation.
    """
    reject = {".."} if allow_current_dir else {".", ".."}
    for segment in path_str.replace("\\", "/").split("/"):
        # Iteratively percent-decode each segment so multi-encoded traversal
        # markers (e.g. '%252e%252e' -> '%2e%2e' -> '..') cannot sneak past
        # the reject-set check. Defends every caller of this guard.
        decoded = segment
        for _ in range(8):
            nxt = _up.unquote(decoded)
            if nxt == decoded:
                break
            decoded = nxt
        if segment in reject or decoded in reject:
            raise PathTraversalError(
                f"Invalid {context} '{path_str}': segment '{segment}' is a traversal sequence"
            )
        if reject_all_dots and decoded and not decoded.strip("."):
            raise PathTraversalError(
                f"Invalid {context} '{path_str}': segment '{segment}' consists only of dots"
            )
        if reject_empty and not segment:
            raise PathTraversalError(
                f"Invalid {context} '{path_str}': path segments must not be empty"
            )


def has_all_dot_component(path_str: str, *, min_dots: int = 1) -> bool:
    """Return whether a literal ``/`` or ``\\`` component is made only of dots.

    Spaces count with the dots: Windows drops trailing dots and spaces from a
    name, so ``...`` or ``.. `` would alias a parent there. Only components with
    at least *min_dots* dots count, so ``a..b.md`` and ``[...slug].astro`` never
    match. No percent-decoding is applied.
    """
    return any(
        part.count(".") >= min_dots and not part.strip(". ")
        for part in path_str.replace("\\", "/").split("/")
        if part
    )


def is_anchored_path(path_str: str) -> bool:
    """Return whether *path_str* is anchored at a root, drive or UNC share on any OS.

    POSIX joins ``C:/x`` onto a base as a plain directory while Windows
    replaces the base with it, so a containment check alone gives different
    verdicts per platform. Callers treat an anchored string as an escape.
    """
    return PurePosixPath(path_str.replace("\\", "/")).is_absolute() or bool(
        PureWindowsPath(path_str).anchor
    )


def strip_extended_prefix_text(text: str) -> str:
    """*text* without a Windows ``\\\\?\\`` or ``\\\\?\\UNC\\`` extended-length prefix.

    ``\\\\?\\C:\\x`` becomes ``C:\\x`` and ``\\\\?\\UNC\\srv\\share`` becomes
    ``\\\\srv\\share``. Any other text, including every POSIX path, is returned
    unchanged, so a shown readlink target keeps its exact text (#5657).
    """
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _strip_extended_prefix(p: Path) -> Path:
    """Strip the ``\\\\?\\`` extended-length prefix that Windows' resolve() may add.

    On Windows, ``Path.resolve()`` can inconsistently add the prefix to
    one path but not another, making ``is_relative_to`` fail even when
    both paths share the same physical root (#886).
    """
    s = str(p)
    stripped = strip_extended_prefix_text(s)
    return p if stripped == s else Path(stripped)


def _is_symlink_loop(exc: BaseException) -> bool:
    """Whether *exc* is a symlink loop: pathlib's RuntimeError, or ELOOP from the walk."""
    if isinstance(exc, OSError):
        return exc.errno == errno.ELOOP
    return isinstance(exc, RuntimeError) and str(exc).startswith("Symlink loop")


def _loop_refusal(looping: Path) -> PathTraversalError:
    """A looping path resolves nowhere, so containment refuses it (fail closed, #6472).

    The type is the existing refusal's; the text names only the path the refusal
    already names, and says what it is instead of claiming it leaves the root.
    """
    return PathTraversalError(f"Path '{looping}' is a symlink loop")


def ensure_path_within(path: Path, base_dir: Path) -> Path:
    """Resolve *path* and assert it lives inside *base_dir*.

    Returns the resolved path on success.  Raises
    :class:`PathTraversalError` if the resolved path escapes *base_dir*.

    This is intentionally strict: symlinks are resolved so that a link
    pointing outside the base is caught as well. A base or path whose
    resolution loops is outside, and refused the same way (fail closed).
    """
    try:
        resolved_base = resolve_path(base_dir)
    except (OSError, RuntimeError) as exc:
        if not _is_symlink_loop(exc):
            raise
        raise _loop_refusal(base_dir) from exc
    return ensure_path_within_resolved(path, _strip_extended_prefix(resolved_base))


def resolve_for_containment(path: Path) -> Path:
    """Resolve *path* once (symlinks followed) for a containment check made now."""
    return _strip_extended_prefix(resolve_path(path))


def resolve_root_for_containment(root: Path) -> Path:
    """:func:`resolve_for_containment` of a project or deploy root, once per command."""
    from apm_cli.utils.realpath import resolve_root

    return _strip_extended_prefix(resolve_root(root))


def resolved_relative_within(resolved: Path, resolved_base: Path) -> str | None:
    """POSIX path of *resolved* under *resolved_base*, or ``None`` when it escapes.

    Both arguments must come from :func:`resolve_for_containment` taken for
    this check: the filesystem is observed once, at resolution, instead of
    resolving the same two paths again for the containment test and again for
    the relative form (``ensure_path_within`` plus ``portable_relpath``). The
    verdict is identical; only the repeated symlink walks are gone.
    """
    # Strip both sides, as ensure_path_within_resolved does (#886): one side
    # may carry the Windows extended-length prefix while the other does not.
    resolved, resolved_base = (
        _strip_extended_prefix(resolved),
        _strip_extended_prefix(resolved_base),
    )
    try:
        return relative_posix(resolved, resolved_base)
    except (TypeError, ValueError):
        return None


def ensure_path_within_resolved(path: Path, resolved_base: Path) -> Path:
    """Resolve *path* and assert containment against a pre-resolved base."""
    resolved_base = _strip_extended_prefix(resolved_base)
    try:
        resolved = _strip_extended_prefix(resolve_path(path))
    except (OSError, RuntimeError) as exc:
        if not _is_symlink_loop(exc):
            raise
        raise _loop_refusal(path) from exc
    try:
        outside = not is_within(resolved, resolved_base) and not escapes_through_user_link(
            path, resolved, resolved_base
        )
    except (TypeError, ValueError) as exc:
        raise PathTraversalError(
            f"Cannot verify containment of '{path}' within '{resolved_base}': {exc}"
        ) from exc
    if outside:
        # At -g a link under HOME is the usual cause: name it, as a write does.
        named = _home_link_refusal(path)
        refusal = PathTraversalError(
            named[0]
            if named
            else (
                f"Path '{path}' resolves to '{resolved}' which is outside "
                f"the allowed base directory '{resolved_base}'"
            )
        )
        if named and named[1]:
            refusal.link_rel = named[1]  # named once per command (cleanup.refused_link)
        raise refusal
    return resolved


def _home_link_refusal(path: Path) -> tuple[str, str | None] | None:
    """The named refusal for the first link between HOME and *path* at ``-g``, or ``None``.

    Returns ``(text, link_rel)``; *link_rel* is the raw HOME-relative link a
    symlinked-deploy refusal names, ``None`` for a foreign-link refusal.
    """
    if not _USER_LINK_ROOTS.get():
        return None
    home = Path(os.path.abspath(Path.home()))
    current = Path(os.path.abspath(path))
    if not current.is_relative_to(home):
        return None
    for candidate in reversed(current.parents):
        if candidate == home or not candidate.is_relative_to(home):
            continue
        if candidate.is_symlink():
            if not user_owned_link(candidate):
                return _foreign_link_refusal(candidate), None
            link_rel = candidate.relative_to(home).as_posix()
            return symlinked_deploy_refusal(link_rel, home), link_rel
    return None


def _caseless(path: Path) -> str:
    """Return *path* folded for a caseless compare (NFC and NFD spellings agree).

    The shared key of :func:`apm_cli.utils.paths.caseless`.
    """
    from .paths import caseless

    return caseless(str(path))


def filesystem_containment(path: Path, root: Path) -> bool | None:
    """Whether *path* is *root* or lies under it, under the file system's case rules.

    ``True`` inside, ``False`` outside, ``None`` when the directory spelled
    like *root* up to case and Unicode form can't be compared with it.
    ``normcase`` folds case where the platform does (Windows); elsewhere a
    case-insensitive volume (default macOS) gives one directory several
    spellings, so that ancestor is asked whether it is the same directory.
    """
    if path == root or path.is_relative_to(root):
        return True
    folded, base = os.path.normcase(path), os.path.normcase(root)
    if folded == base or folded.startswith(os.path.join(base, "")):
        return True
    spelled = _caseless(root)
    for ancestor in (path, *path.parents):
        if _caseless(ancestor) == spelled:
            try:
                return os.path.samefile(ancestor, root)
            except OSError:
                return None
    return False


def _collapse_relative_parts(base_dir: Path, parts: tuple[str, ...]) -> list[str] | None:
    """Collapse ``..`` below *base_dir*; ``None`` when it escapes or steps back over a link."""
    kept: list[str] = []
    for part in parts:
        if part == "..":
            if not kept or _existing_link(base_dir.joinpath(*kept)):
                return None
            kept.pop()
        elif part != ".":
            kept.append(part)
    return kept


# A reparse point whose tag is a name surrogate (a symbolic link, a directory junction,
# a WSL symlink) names another path; data-only tags (cloud files) do not.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_IO_REPARSE_TAG_NAME_SURROGATE = 0x20000000


def _is_link(path: Path) -> bool:
    """Whether *path* is a link of any kind (never its target), from one ``lstat``."""
    return is_link_stat(path.lstat())


def is_link_stat(info: os.stat_result) -> bool:
    """Whether an ``lstat`` result is a link of any kind: a symlink or a name-surrogate
    reparse point (a Windows junction)."""
    if S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    tag = getattr(info, "st_reparse_tag", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT and tag & _IO_REPARSE_TAG_NAME_SURROGATE)


def _existing_link(path: Path) -> bool:
    """:func:`_is_link`, with a missing path counting as no link."""
    try:
        return _is_link(path)
    except FileNotFoundError:
        return False


def linked_component_rel(base_dir: Path, rel: Path) -> str:
    """The linked component of *rel* a refusal names (``.agents`` for ``.agents/skills``).

    The refusal shows where that link points (#5657); *rel* itself is named when
    the walk cannot pin the link.
    """
    try:
        link = first_symlink_component(base_dir, base_dir / rel)
    except (OSError, ValueError):
        link = None
    return link.relative_to(base_dir).as_posix() if link is not None else rel.as_posix()


def first_symlink_component(base_dir: Path, path: Path) -> Path | None:
    """Return the first symlinked component of *path* below *base_dir*, or ``None``.

    ``..`` is collapsed first; the walk stops at the first missing component.
    Raises ``ValueError`` when *path* is not under *base_dir* or a ``..``
    escapes it or steps back over a link, and ``OSError`` when a component
    cannot be inspected; :func:`has_symlink_component` turns both into a refusal.
    """
    parts = _collapse_relative_parts(base_dir, relative_to(path, base_dir).parts)
    if parts is None:
        raise ValueError(f"{path} leaves {base_dir} or steps back over a link")
    if parts and proven_link_free(base_dir.joinpath(*parts[:-1])):
        # Every component up to the leaf's directory was proven link-free this
        # command (utils/realpath.py); only the leaf can be a link.
        leaf = base_dir.joinpath(*parts)
        try:
            return leaf if _is_link(leaf) and not followed_user_link(leaf) else None
        except FileNotFoundError:
            return None
    current = base_dir
    for part in parts:
        current /= part
        try:
            linked = _is_link(current)
        except FileNotFoundError:
            return None
        if linked and not followed_user_link(current):
            return current
    return None


class NotRegularFileError(OSError):
    """Raised by :func:`open_regular_file` for a FIFO, socket, device or directory."""


# errnos an open of a non-regular file fails with before fstat can judge it: a
# socket (ENXIO; EOPNOTSUPP on macOS) and, on Windows, a directory (EACCES).
_SPECIAL_OPEN_ERRORS = frozenset(
    code
    for code in (errno.ENXIO, getattr(errno, "EOPNOTSUPP", None), errno.EACCES, errno.EISDIR)
    if code is not None
)


def _not_regular(path: Path, *, follow_links: bool) -> bool:
    """Whether *path* exists and is not a regular file (a permission error on one stays)."""
    try:
        mode = os.stat(path).st_mode if follow_links else os.lstat(path).st_mode
    except OSError:
        return False
    return not S_ISREG(mode)


def open_regular_file(path: Path, *, follow_links: bool = False) -> BinaryIO:
    """Open *path* for binary reading only as a regular file.

    Never blocking: the file is opened non-blocking, then judged on the
    opened descriptor, so a FIFO, device or directory raises
    ``NotRegularFileError`` instead of waiting for a writer; so does a socket
    or (on Windows) a directory, which fail to open before ``fstat``. Unless *follow_links*, never through a
    final-component link; where ``O_NOFOLLOW`` is unavailable (Windows) a
    link is refused by ``lstat`` first. With *follow_links* the file a link
    points at must itself be regular.
    """
    descriptor, _size = _open_regular_descriptor(path, follow_links=follow_links)
    try:
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def read_regular_file(path: Path, *, follow_links: bool = False, limit: int | None = None) -> bytes:
    """The bytes :func:`open_regular_file` would read, refused the same way.

    Read on the judged descriptor itself: one open, as ``Path.read_bytes``
    makes, with no second file object over it. Past *limit* bytes the file is
    refused (``EFBIG``) and read no further.
    """
    descriptor, size = _open_regular_descriptor(path, follow_links=follow_links)
    try:
        if limit is not None and size > limit:
            raise OSError(errno.EFBIG, f"larger than {limit} bytes", str(path))
        chunks, total = [], 0
        step = max(size + 1, 1 << 16) if limit is None else min(max(size + 1, 1 << 16), limit + 1)
        while chunk := os.read(descriptor, step):
            chunks.append(chunk)
            total += len(chunk)
            if limit is not None and total > limit:  # it grew after the size was read
                raise OSError(errno.EFBIG, f"larger than {limit} bytes", str(path))
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def descriptor_walk_supported() -> bool:
    """Whether folders can be opened no-follow and their children opened relative to
    them (POSIX ``openat``); Windows has no ``dir_fd``."""
    return (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and "open" in {getattr(fn, "__name__", "") for fn in os.supports_dir_fd}
        and "scandir" in {getattr(fn, "__name__", "") for fn in os.supports_fd}
    )


def open_directory_at(name: str | Path, dir_fd: int | None = None) -> int:
    """A descriptor of the folder *name* (relative to *dir_fd* when given), never
    through a link: ``O_NOFOLLOW`` makes a folder swapped for a link fail (ELOOP).
    The caller closes it."""
    return os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=dir_fd)


def open_regular_file_at(dir_fd: int, name: str) -> BinaryIO:
    """:func:`open_regular_file` for *name* inside the folder open as *dir_fd*.

    The open is relative to that descriptor, so no path is re-resolved: a parent
    folder swapped for a link after it was opened cannot redirect the read.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(name, flags, dir_fd=dir_fd)
    try:
        if not S_ISREG(os.fstat(descriptor).st_mode):
            raise NotRegularFileError(errno.EINVAL, "not a regular file", name)
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _open_regular_descriptor(path: Path, *, follow_links: bool) -> tuple[int, int]:
    """The non-blocking open and ``S_ISREG`` judgment behind :func:`open_regular_file`.

    Returns the open descriptor and the file's size; the caller closes it.
    """
    if not follow_links and not hasattr(os, "O_NOFOLLOW") and _existing_link(Path(path)):
        raise OSError(errno.ELOOP, "refusing to read through a link", str(path))
    nofollow = 0 if follow_links else getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        # Judge the file, not the errno: a socket or a Windows directory never opens.
        if exc.errno in _SPECIAL_OPEN_ERRORS and _not_regular(path, follow_links=follow_links):
            raise NotRegularFileError(errno.EINVAL, "not a regular file", str(path)) from exc
        raise
    try:
        status = os.fstat(descriptor)
        if not S_ISREG(status.st_mode):
            raise NotRegularFileError(errno.EINVAL, "not a regular file", str(path))
        return descriptor, status.st_size
    except BaseException:
        os.close(descriptor)
        raise


def has_symlink_component(base_dir: Path, path: Path, *, raise_on_error: bool = False) -> bool:
    """Reject linked components (symbolic links and Windows junctions) below *base_dir*,
    optionally preserving access errors for diagnostics.

    ``..`` is collapsed first, so a missing directory followed by ``..``
    cannot hide a linked component after it.
    """
    try:
        return first_symlink_component(base_dir, path) is not None
    except OSError:
        if raise_on_error:
            raise
        return True
    except ValueError:
        return True


def status_or_none(path: Path, *, follow_links: bool = False) -> os.stat_result | None:
    """*path*'s status, or ``None`` only when it is missing (``ENOENT``, ``ENOTDIR``).

    Any other failure (``EACCES``, I/O) raises, so a caller never reads a path it
    cannot inspect as absent (#6649). ``os.path.exists``/``lexists`` return False there.
    """
    try:
        return os.stat(path) if follow_links else os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def present(path: Path, *, follow_links: bool = False) -> bool:
    """Whether *path* exists; one that cannot be probed counts as present (#6649)."""
    try:
        return status_or_none(path, follow_links=follow_links) is not None
    except OSError:
        return True


def entries_named(
    folder: Path, prefix: str, suffix: str = "", *, probe: bool = False
) -> list[Path]:
    """*folder*'s entries named ``<prefix>...<suffix>``, sorted; ``[]`` only when it is missing.

    ``Path.glob`` yields nothing for a folder it can search but not list, so it
    reads an unlistable folder as empty. Here any failure but a missing folder
    (``EACCES``, I/O) raises, so a caller never takes it for one with no entries (#6649).
    *probe* stats *folder* first, as ``glob`` does: a folder usually missing costs one
    stat rather than a failed listing (#6649 J2).
    """
    try:
        if probe:
            os.stat(folder)
        with os.scandir(folder) as found:
            names = [e.name for e in found if e.name.startswith(prefix) and e.name.endswith(suffix)]
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [folder / name for name in sorted(names)]


def read_regular_or_none(path: Path, *, follow_links: bool = False) -> bytes | None:
    """The bytes :func:`read_regular_file` reads, or ``None`` when *path* is missing."""
    try:
        return read_regular_file(path, follow_links=follow_links)
    except (FileNotFoundError, NotADirectoryError):
        return None


def unlink_in(folder: int | None, path: Path) -> None:
    """Remove *path* by name in *folder* (from :func:`folder_without_links`), or by path
    where ``dir_fd`` is unsupported."""
    os.unlink(path if folder is None else path.name, dir_fd=folder)


def rename_in(folder: int | None, path: Path, new: Path) -> None:
    """Rename *path* to *new*, both entries of *folder*, by name in it (or by path where
    ``dir_fd`` is unsupported). *new* names no existing entry."""
    if folder is None:
        os.replace(path, new)
    else:
        os.rename(path.name, new.name, src_dir_fd=folder, dst_dir_fd=folder)


@contextlib.contextmanager
def folder_without_links(base_dir: Path, folder: Path) -> Iterator[int | None]:
    """*folder* opened without following a link, for ``dir_fd`` operations on its entries.

    A linked component below *base_dir* is refused first (``ELOOP``). Yields ``None``
    where ``dir_fd`` operations are unsupported (Windows): the component check is the
    guard there. The unfinished-install marker and record store use it (#6649).
    """
    if has_symlink_component(base_dir, folder, raise_on_error=True):
        raise OSError(errno.ELOOP, "refusing to act through a link", str(folder))
    if not hasattr(os, "O_DIRECTORY") or not {os.unlink, os.rename} <= os.supports_dir_fd:
        yield None
        return
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        yield fd
    finally:
        os.close(fd)


def _collapse_unlinked(path: Path) -> Path | None:
    """Collapse ``..`` in *path*; ``None`` when a ``..`` steps back over a symlink."""
    path = path if path.is_absolute() else Path.cwd() / path
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if part == "..":
            if current.is_symlink():
                return None
            current = current.parent
        else:
            current /= part
    return current


def user_config_crosses_link(path: Path, root: Path) -> bool:
    """Whether a user config *path* is, or is reached through, a symlink.

    Below ``$HOME`` every component counts; outside it, *root* and everything
    below it. A ``..`` that steps back over a symlink counts too; otherwise the
    path is checked in its collapsed form, so an equivalent spelling passes.
    """
    home = _collapse_unlinked(Path.home())
    path, root = _collapse_unlinked(path), _collapse_unlinked(root)
    if home is None or path is None or root is None:
        return True
    if path.is_relative_to(home):
        return has_symlink_component(home, path)
    return has_symlink_component(root.parent, path)


def safe_rmtree(path: Path, base_dir: Path) -> None:
    """Remove *path* only if it resolves within *base_dir*.

    Drop-in replacement for ``shutil.rmtree(path)`` at sites where the
    target is derived from user-controlled input.  Uses retry logic for
    transient file-lock errors (e.g. antivirus scanning on Windows).
    """
    ensure_path_within(path, base_dir)
    robust_rmtree(path)
