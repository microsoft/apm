"""The checkout holding a project, read from ``.git`` without running Git.

One owner for finding a working tree's own Git directory: the personal skill
record (:mod:`apm_cli.personal.store`) and the released-source record
(:mod:`apm_cli.core.released_sources`) both live there, so each checkout has its
own, Git never stages it and it moves with the checkout.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

STATE_DIRNAME = "apm"
# Per-clone state in <git-dir>/apm/: one file per concern, and named sub-folders
# holding one file per key (released-sources/<key>, #6571).
_STATE_FILES = frozenset({"personal-skills", "harness-overlay", "notices"})
_STATE_FOLDERS = frozenset({"released-sources"})
_STATE_KEY = re.compile(r"^[0-9a-f]{1,64}$")


class CheckoutError(Exception):
    """A ``.git`` that is not followed: a link, unreadable, or not this checkout's."""


class MovedWorktreeError(CheckoutError):
    """A linked worktree whose Git directory no longer points back at it: moved without
    git (``git worktree repair`` or ``git worktree move`` is git's fix)."""

    @property
    def reason(self) -> str:
        return "this worktree was moved without git, so its link to the repository is broken"

    @property
    def remedy(self) -> str:
        return "run 'git worktree repair' (or move it back and use 'git worktree move'), then rerun"


class ForeignGitDirError(MovedWorktreeError):
    """A ``.git`` file naming a Git directory that is not this checkout's: another
    repository's, a copied submodule's, or a folder that is no Git directory."""

    @property
    def reason(self) -> str:
        return str(self)

    @property
    def remedy(self) -> str:
        return "correct or remove that .git file, then rerun"


@dataclass(frozen=True)
class GitCheckout:
    """One working tree: the project, its own Git directory and the folder holding ``.git``."""

    project: Path
    git_dir: Path
    worktree: Path


def norm_path(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _linked_marker(path: Path) -> bool:
    """Whether *path* exists as a link (any name-surrogate reparse point included)."""
    from apm_cli.utils.path_security import is_link_stat

    try:
        return is_link_stat(os.lstat(path))
    except FileNotFoundError:
        return False


def read_small(path: Path, limit: int = 1 << 16) -> str:
    """Text of a regular file, never blocking on a FIFO or following a link."""
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read(limit).decode("utf-8", errors="replace")


_CONFIG_KEY = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_CONFIG_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "b": "\b"}


def _config_value(text: str, at: int) -> tuple[str | None, int]:
    """The Git config value starting at *at*, decoded as Git does, and where it ends:
    whitespace outside quotes trimmed at both ends, ``#`` or ``;`` outside quotes
    starting a comment, double quotes removed, Git's five escapes decoded and a final
    backslash continuing the line. ``None`` where Git rejects it (an unknown escape,
    an unclosed quote)."""
    value, quoted, comment, space = "", False, False, 0
    while True:
        char = text[at] if at < len(text) else "\n"
        at += 1
        if char == "\n":
            return (None if quoted else value), at
        if comment:
            continue
        if char.isspace() and not quoted:
            space += 1 if value else 0
            continue
        if char in "#;" and not quoted:
            comment = True
            continue
        value, space = value + " " * space, 0
        if char == "\\":
            char = text[at] if at < len(text) else "\n"
            at += 1
            if char == "\n":
                continue
            if char not in _CONFIG_ESCAPES:
                return None, at
            value += _CONFIG_ESCAPES[char]
        elif char == '"':
            quoted = not quoted
        else:
            value += char


def _core_worktree(text: str) -> str | None:
    """The last ``core.worktree`` a Git config file sets, or ``None`` (unset, unparsable)."""
    text = text.replace("\r\n", "\n")
    section, found, at = "", None, 0
    while at < len(text):
        char = text[at]
        if char.isspace():
            at += 1
        elif char in "#;":
            end = text.find("\n", at)
            at = len(text) if end < 0 else end
        elif char == "[":
            end = text.find("]", at)
            if end < 0:
                return None
            section, at = text[at + 1 : end].lower(), end + 1
        elif (key := _CONFIG_KEY.match(text, at)) is None:
            return None
        else:
            at = key.end()
            while text[at : at + 1] in (" ", "\t"):
                at += 1
            if text[at : at + 1] in ("", "\n"):
                continue
            if text[at] != "=":
                return None
            value, at = _config_value(text, at + 1)
            if value is None:
                return None
            if section == "core" and key.group().lower() == "worktree":
                found = value
    return found


def _names_this_worktree(git_dir: Path, root: Path) -> bool:
    """Whether *git_dir*'s ``config`` sets ``core.worktree`` to *root*, as ``git submodule
    add`` writes it; a relative value resolves against *git_dir*, as Git does."""
    try:
        value = _core_worktree(read_small(git_dir / "config"))
    except OSError:
        return False
    if not value:
        return False
    try:
        return norm_path(git_dir / value) == norm_path(root)
    except (OSError, ValueError):
        return False


def _linked_worktree(candidate: Path, marker: Path) -> Path:
    """The Git directory a ``.git`` file names: a submodule's (no ``commondir``, its
    ``core.worktree`` naming *candidate*) taken as it is, any other (a linked
    worktree's) proven to point back at *marker*; one with neither proof and no
    ``commondir`` is not this checkout's (:class:`ForeignGitDirError`)."""
    try:
        text = read_small(marker)
    except OSError as exc:
        raise CheckoutError(f"The checkout marker {marker} cannot be read ({exc}).") from exc
    line = next((ln for ln in text.splitlines() if ln.startswith("gitdir:")), "")
    target = Path(line[len("gitdir:") :].strip()) if line else None
    if target is None or not str(target):
        raise CheckoutError(f"The checkout marker {marker} names no Git directory.")
    if not target.is_absolute():
        target = candidate / target
    if _linked_marker(target) or not target.is_dir():
        raise CheckoutError(f"The Git directory {target} of this checkout is a link or missing.")
    linked = os.path.lexists(target / "commondir")
    if not linked and _names_this_worktree(target, candidate):
        return Path(os.path.realpath(target))
    try:
        back = Path(read_small(target / "gitdir").strip())
    except OSError:
        back = None
    if back is not None and norm_path(back) == norm_path(marker):
        return Path(os.path.realpath(target))
    if not linked:
        raise ForeignGitDirError(
            f"the .git file names {target}, which is not this checkout's Git directory"
        )
    raise MovedWorktreeError(f"The Git directory {target} does not belong to this checkout.")


def find_git_checkout(project: Path) -> GitCheckout | None:
    """The checkout holding *project*, read from ``.git`` without running Git.

    One walk per project spelling per command: inside an invocation scope the
    answer (or its refusal) is kept for every later caller (the overlay, the
    personal store, the released-sources record); a lifecycle script's
    ``forget_invocation_memos`` drops it, and outside a scope every call walks.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("git-checkout")
    key = os.fspath(project)
    if memo is not None and key in memo:
        found = memo[key]
        if isinstance(found, CheckoutError):
            raise type(found)(str(found))
        return found
    try:
        found = _walk_to_checkout(project)
    except CheckoutError as exc:
        if memo is not None:
            memo[key] = exc
        raise
    if memo is not None:
        memo[key] = found
    return found


def _walk_to_checkout(project: Path) -> GitCheckout | None:
    """The checkout holding *project*: the walk :func:`find_git_checkout` keeps.

    A ``.git`` directory is the main worktree's Git directory; a ``.git`` file
    (``gitdir: <path>``) points a linked worktree at its own one, which must
    point back at it, or a submodule at one whose ``core.worktree`` names it. A
    ``.git`` that is a link is refused before anything is resolved, so no
    checkout can reach another checkout's state.
    """
    import stat

    from apm_cli.utils.path_security import is_link_stat
    from apm_cli.utils.paths import nearest_git_entry
    from apm_cli.utils.realpath import resolve_path

    # The nearest ``.git`` comes from the walk repository_root shares (one lstat per
    # folder, once per process); only that marker is lstat'd again here, and a cached
    # entry that is gone takes one fresh walk. The resolved project has no link on its
    # path, so a ``.git`` folder that is not a link is its own resolved form.
    project = resolve_path(Path(project))
    candidate = nearest_git_entry(project)
    if candidate is None:
        return None
    marker = candidate / ".git"
    try:
        info = os.lstat(marker)
    except FileNotFoundError:
        nearest_git_entry.cache_clear()
        candidate = nearest_git_entry(project)
        if candidate is None:
            return None
        marker = candidate / ".git"
        info = os.lstat(marker)
    if is_link_stat(info):
        raise CheckoutError(f"The checkout marker {marker} is a link; it is not followed.")
    if stat.S_ISDIR(info.st_mode):
        return GitCheckout(project=project, git_dir=marker, worktree=candidate)
    return GitCheckout(
        project=project, git_dir=_linked_worktree(candidate, marker), worktree=candidate
    )


def checkout_state_file(git_dir: Path, name: str, *, refuse_links: bool = True) -> Path:
    """This checkout's ``<git-dir>/apm/<name>.json``: the one builder of a path there.

    *name* is a per-clone concern (``personal-skills``, ``harness-overlay``,
    ``notices``) or ``<folder>/<key>`` for a named sub-folder
    (``released-sources/<hex key>``). A link on the path raises
    :class:`CheckoutError` unless *refuse_links* is False (a caller that reports
    the link itself). The folder is not created here.
    """
    folder, _, key = name.partition("/")
    known = (
        (folder in _STATE_FOLDERS and _STATE_KEY.fullmatch(key)) if key else name in _STATE_FILES
    )
    if not known:
        raise ValueError(f"unknown per-clone state {name!r}")
    path = Path(git_dir) / STATE_DIRNAME / f"{name}.json"
    if refuse_links:
        from apm_cli.utils.path_security import has_symlink_component

        if has_symlink_component(Path(git_dir), path):
            raise CheckoutError(
                f"A link sits on the per-clone state path {path}; it is not followed."
            )
    return path
