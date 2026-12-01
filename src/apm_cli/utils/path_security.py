"""Centralised path-security helpers for APM CLI.

Every filesystem operation whose target is derived from user-controlled
input (dependency strings, ``virtual_path``, ``apm.yml`` fields) **must**
pass through one of these guards before touching the disk.

Design
------
* ``validate_path_segments`` rejects traversal sequences (``.`` / ``..``)
  at parse time -- before any path is constructed or written.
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
import threading
import urllib.parse as _up
from collections.abc import Iterable, Iterator
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import BinaryIO

from .file_ops import robust_rmtree
from .paths import is_within, relative_posix, relative_to
from .realpath import proven_link_free, resolve_path
from .user_link_policy import APM_OWN_STATE_NAMES, USER_LINK_ROOTS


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
    # TEST-ONLY seam (QL R117): it can only make a path look foreign, so a set
    # variable fails safe (more refusals, never fewer). A real chown cell runs
    # on Linux CI (test_user_scope_install_refuses_a_target_chowned_to_nobody).
    faked = os.environ.get("APM_TEST_FOREIGN_OWNED")
    if faked and any(
        path == root or path.startswith(root.rstrip(os.sep) + os.sep)
        for root in faked.split(os.pathsep)
        if root
    ):
        return 65534
    return (os.stat(path) if follow else os.lstat(path)).st_uid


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


def user_owned_link(link: Path) -> bool:
    """Whether the current user owns *link*, every link it chains through and its target.

    The one owner check of a user-scope write through a link (#5578): each
    link hop, the final target and, for a regular file replaced atomically,
    the directory holding it must belong to ``getuid()``. The target must be
    a directory or a regular file; anything foreign or special is refused.

    The verdict is memoized per command, keyed by the link's identity
    (``st_dev``, ``st_ino``, ``st_mode``, ``st_ctime_ns``) and its readlink
    target: a repeat costs one ``lstat`` and one ``readlink`` instead of the
    full walk, and a link replaced or retargeted mid-command is judged afresh.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    text = os.path.abspath(link)
    memo = invocation_memo("user-owned-link-verdicts")
    if memo is None:
        return _user_owned_link(text)
    try:
        info = os.lstat(text)
        target = os.readlink(text) if S_ISLNK(info.st_mode) else None
    except OSError:
        return False
    key = (text, info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns, target)
    verdict = memo.get(key)
    if verdict is None:
        verdict = memo[key] = _user_owned_link(text)
    return verdict


def _user_owned_link(link: str) -> bool:
    """:func:`user_owned_link` without the memo."""
    getuid = getattr(os, "getuid", None)
    uid = getuid() if getuid else None
    current = os.path.abspath(link)
    budget = [40]
    try:
        for _ in range(40):
            if uid is not None and _owner_uid(current, follow=False) != uid:
                return False
            if not os.path.islink(current):
                break
            current = os.path.join(os.path.dirname(current), os.readlink(current))
            # A hop's target may route through further links (a "bridge" directory).
            if uid is not None and not _expansion_links_owned(
                os.path.dirname(current), uid, budget
            ):
                return False
        else:
            return False
        real = os.path.realpath(link)
        mode = os.stat(real).st_mode
        if uid is not None and _owner_uid(real, follow=True) != uid:
            return False
        if S_ISDIR(mode):
            return True
        if not S_ISREG(mode):
            return False
        parent = os.path.dirname(real)
        return uid is None or _owner_uid(parent, follow=True) == uid
    except OSError:
        return False


def _under_link_root(text: str, roots: Iterable[str]) -> bool:
    """Whether the absolute path *text* is a user-scope link root or lies below one."""
    return any(text == r or text.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def followed_user_link(link: Path) -> bool:
    """Whether *link* is one a user-scope command writes through (#5578).

    It lies at or below an active harness root and :func:`user_owned_link`
    holds: the user owns the link, every hop and the target, which is a
    directory or a regular file. A dangling link, a loop, a FIFO, a device or
    anything another user owns is never followed, so it stays refused.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return False
    text = os.path.abspath(link)
    if not any(text == root or text.startswith(root.rstrip(os.sep) + os.sep) for root in roots):
        return False
    if os.path.basename(text) in APM_OWN_STATE_NAMES:
        return False
    return user_owned_link(Path(text))


_JUST_VERIFIED = threading.local()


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
    home = os.path.abspath(Path.home()).rstrip(os.sep) + os.sep
    current = Path(os.path.abspath(path))
    text = str(current)
    # One walk per write: the seam walks the full path just before the write; the
    # publish step's asks for it or an ancestor reuse that walk until the seam
    # ends the write (forget_verified_write); every new write walks again.
    verified = getattr(_JUST_VERIFIED, "path", None)
    if verified is not None and (verified == text or verified.startswith(text + os.sep)):
        return None
    found = _walk_foreign_link(current, roots, home)
    _JUST_VERIFIED.path = text if found is None else None
    return found


def forget_verified_write() -> None:
    """End the current write: the next ask walks again (the seam calls it after each write)."""
    _JUST_VERIFIED.path = None


def _walk_foreign_link(current: Path, roots: tuple[str, ...], home: str) -> Path | None:
    """:func:`foreign_user_link`'s walk: one ``lstat`` per component under HOME."""
    for candidate in reversed((current, *current.parents)):
        text = str(candidate)
        under_root = any(text == r or text.startswith(r.rstrip(os.sep) + os.sep) for r in roots)
        if not under_root and not text.startswith(home):
            continue
        try:
            info = os.lstat(text)
        except OSError:
            return None  # the walk stops at the first missing component
        if S_ISLNK(info.st_mode) and not (
            followed_user_link(candidate) if under_root else user_owned_link(candidate)
        ):
            return candidate
    return None


def refuse_foreign_user_link(path: Path) -> None:
    """Raise :class:`PathTraversalError` naming ``link -> target`` for :func:`foreign_user_link`."""
    link = foreign_user_link(path)
    if link is not None:
        raise PathTraversalError(_foreign_link_refusal(link))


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
    current = Path(os.path.abspath(path))
    if ".." in current.parts:
        return None
    from apm_cli.core.invocation_memo import invocation_memo

    # A name, never a write decision (every write re-walks at write time), so
    # one walk per path per command is enough.
    memo = invocation_memo("user-link-logical-paths")
    key = (str(current), roots)
    if memo is not None and key in memo:
        return memo[key]
    logical = _logical_path(current, roots)
    if memo is not None:
        memo[key] = logical
    return logical


def _logical_path(current: Path, roots: tuple[str, ...]) -> Path | None:
    """:func:`user_link_logical_path` without the path memo.

    Directories are answered once per command (a name, never a write
    decision), so a path costs one ``lstat`` for its leaf, not one per component.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    dirs = invocation_memo("user-link-logical-dirs")

    def logical(candidate: Path) -> Path | None:
        text = str(candidate)
        if not _under_link_root(text, roots):
            # Above every root nothing is followed, so neither is anything above it.
            return None
        key = (text, roots)
        if dirs is not None and key in dirs:
            return dirs[key]
        above = logical(candidate.parent) if candidate.parent != candidate else None
        if above is not None:
            found: Path | None = above / candidate.name
        elif candidate.is_symlink() and followed_user_link(candidate):
            found = _strip_extended_prefix(resolve_path(candidate.parent)) / candidate.name
        else:
            found = None
        if dirs is not None and candidate != current:
            dirs[key] = found
        return found

    return logical(current)


def escapes_through_user_link(path: Path, resolved: Path, resolved_base: Path) -> bool:
    """Whether *path* leaves *resolved_base* only through a link the user owns (#5578).

    The deepest followed link on *path* must itself sit inside the base (its
    directory resolves under *resolved_base*), and *resolved* must stay inside
    that link's own target. A path that leaves the base first (a package
    reference climbing into ``~/.claude``) is never admitted. Consulted only
    after a containment check fails, so the common path pays nothing.
    """
    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return False
    current = Path(os.path.abspath(path))
    for candidate in (current, *current.parents):
        if (
            _under_link_root(str(candidate), roots)
            and candidate.is_symlink()
            and followed_user_link(candidate)
        ):
            parent = _strip_extended_prefix(resolve_path(candidate.parent))
            if not is_within(parent, _strip_extended_prefix(resolved_base)):
                return False
            target = _strip_extended_prefix(resolve_path(candidate))
            return is_within(_strip_extended_prefix(resolved), target)
    return False


def symlinked_deploy_refusal(link: str) -> str:
    """The one refusal for a deploy reached through a linked directory (#5174, #5287).

    *link* is repository- or user-controlled: it is shown as printable ASCII (#5215).
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    return (
        f"Refusing deployment through a symlinked path component: {printable_ascii_text(link)}. "
        "Replace the symlink with a regular directory or remove it, then retry."
    )


class SymlinkedDeployError(PathTraversalError):
    """A deploy path crosses a symlinked directory; *link* is relative to its root."""

    def __init__(self, link: str) -> None:
        super().__init__(symlinked_deploy_refusal(link))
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


def _strip_extended_prefix(p: Path) -> Path:
    """Strip the ``\\\\?\\`` extended-length prefix that Windows' resolve() may add.

    On Windows, ``Path.resolve()`` can inconsistently add the prefix to
    one path but not another, making ``is_relative_to`` fail even when
    both paths share the same physical root (#886).
    """
    s = str(p)
    if s.startswith("\\\\?\\"):
        return Path(s[4:])
    return p


def ensure_path_within(path: Path, base_dir: Path) -> Path:
    """Resolve *path* and assert it lives inside *base_dir*.

    Returns the resolved path on success.  Raises
    :class:`PathTraversalError` if the resolved path escapes *base_dir*.

    This is intentionally strict: symlinks are resolved so that a link
    pointing outside the base is caught as well.
    """
    return ensure_path_within_resolved(
        path,
        _strip_extended_prefix(resolve_path(base_dir)),
    )


def resolve_for_containment(path: Path) -> Path:
    """Resolve *path* once (symlinks followed) for a containment check made now."""
    return _strip_extended_prefix(resolve_path(path))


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
    resolved = _strip_extended_prefix(resolve_path(path))
    resolved_base = _strip_extended_prefix(resolved_base)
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
        raise PathTraversalError(
            _home_link_refusal(path)
            or (
                f"Path '{path}' resolves to '{resolved}' which is outside "
                f"the allowed base directory '{resolved_base}'"
            )
        )
    return resolved


def _home_link_refusal(path: Path) -> str | None:
    """The named refusal for the first link between HOME and *path* at ``-g``, or ``None``."""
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
                return _foreign_link_refusal(candidate)
            return symlinked_deploy_refusal(candidate.relative_to(home).as_posix())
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


def open_regular_file(path: Path) -> BinaryIO:
    """Open *path* for binary reading only as a regular file.

    Never through a final-component link and never blocking: the file is
    opened non-blocking, then judged on the opened descriptor, so a FIFO or
    device raises ``OSError`` instead of waiting for a writer. Where
    ``O_NOFOLLOW`` is unavailable (Windows) a link is refused by ``lstat``
    first.
    """
    if not hasattr(os, "O_NOFOLLOW") and _existing_link(Path(path)):
        raise OSError(errno.ELOOP, "refusing to read through a link", str(path))
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags)
    try:
        if not S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        return os.fdopen(descriptor, "rb")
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
