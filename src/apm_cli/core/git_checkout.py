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
    checkout's ``.git``, a copied submodule's, a bare repository, or a folder that is
    no Git directory."""

    @property
    def reason(self) -> str:
        return str(self)

    @property
    def remedy(self) -> str:
        return "correct or remove that .git file, then rerun"


class UnreadGitConfigError(ForeignGitDirError):
    """A ``.git`` file naming a Git directory whose ``config`` APM cannot fully read
    and evaluate (an ``[include]`` or ``[includeIf]`` section, a line Git rejects, or
    over the size limit): whether it is this checkout's own stays unknown, so only the
    personal layer is off. Its arguments are the reason and the remedy."""

    def __str__(self) -> str:
        return self.args[0]

    @property
    def remedy(self) -> str:
        return self.args[1]


_PERSONAL_OFF = "only personal settings are off for this checkout; the team install is complete"


def _unread_config(config: Path, include: str | None) -> UnreadGitConfigError:
    """Why *config* leaves its Git directory unproven, and the step that settles it."""
    if include is not None:
        from apm_cli.utils.credential_rendering import mask_text_userinfo
        from apm_cli.utils.diagnostics import printable_ascii_text

        # An includeIf condition may carry a credential URL or a terminal escape.
        shown = printable_ascii_text(mask_text_userinfo(include))
        return UnreadGitConfigError(
            f"the Git config {config} includes other files ({shown}), so APM cannot tell "
            f"whether its Git directory is this checkout's; {_PERSONAL_OFF}",
            f"to use personal settings here, remove every [include] and [includeIf] section "
            f"from {config} (copy the settings the included files set into that file first), "
            "then rerun",
        )
    from apm_cli.policy._remote import command_path_argument

    quoted = command_path_argument(str(config))
    rejects = f"`git config --file {quoted} --list`" if quoted else "Git's config parser"
    return UnreadGitConfigError(
        f"the Git config {config} is over 64 KiB or has a line APM cannot read, so APM "
        f"cannot tell whether its Git directory is this checkout's; {_PERSONAL_OFF}",
        f"to use personal settings here, keep {config} under 64 KiB with no line "
        f"{rejects} rejects, then rerun",
    )


def _denied_config(config: Path, error: OSError) -> UnreadGitConfigError:
    """*config* exists but cannot be opened or read, and the step that settles it."""
    from apm_cli.policy._remote import command_path_argument

    quoted = command_path_argument(str(config))
    step = f"run `chmod u+r {quoted}`" if quoted and os.name != "nt" else "make it readable"
    return UnreadGitConfigError(
        f"the Git config {config} cannot be read ({error.strerror or error}), so APM "
        f"cannot tell whether its Git directory is this checkout's; {_PERSONAL_OFF}",
        f"to use personal settings here, {step}, then rerun",
    )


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


_SMALL_LIMIT = 1 << 16


def read_small(path: Path, limit: int = _SMALL_LIMIT) -> str:
    """Text of a regular file, never blocking on a FIFO or following a link."""
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return handle.read(limit).decode("utf-8", errors="replace")


def _read_whole_small(path: Path, limit: int = _SMALL_LIMIT) -> str | None:
    """Text of a regular file of at most *limit* bytes, or ``None`` when it is longer
    (a cut-off read could miss a later setting)."""
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        return None
    return data.decode("utf-8", errors="replace")


_CONFIG_KEY = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_CONFIG_HEADER = re.compile(r'([A-Za-z0-9.-]+)(?:[ \t]+"(?:[^"\\\n]|\\[^\n])*")?\]')
# Git's own isspace(): no form feed, vertical tab or non-ASCII space.
_GIT_SPACE = frozenset(" \t\n\r")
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
        if char in _GIT_SPACE and not quoted:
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


def _core_settings(text: str) -> dict[str, str | None] | str | None:
    """The last value each ``core.<key>`` of a Git config file sets (``None`` for a key
    written without ``=``, which Git reads as true); ``None`` when any line or section
    header is one Git rejects; the header of the first ``[include]`` or ``[includeIf]``
    section, whose files may set ``core`` keys this text does not show."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    section, found, at = "", {}, 0
    while at < len(text):
        char = text[at]
        if char in _GIT_SPACE:
            at += 1
        elif char in "#;":
            end = text.find("\n", at)
            at = len(text) if end < 0 else end
        elif char == "[":
            header = _CONFIG_HEADER.match(text, at + 1)
            if header is None:
                return None
            if header.group(1).lower() in ("include", "includeif"):
                return text[at : header.end()]
            section, at = header.group()[:-1].lower(), header.end()
        elif (key := _CONFIG_KEY.match(text, at)) is None:
            return None
        else:
            at = key.end()
            while text[at : at + 1] in (" ", "\t"):
                at += 1
            value: str | None = None
            if text[at : at + 1] not in ("", "\n"):
                if text[at] != "=":
                    return None
                value, at = _config_value(text, at + 1)
                if value is None:
                    return None
            if section == "core":
                # Git reads a value as a C string: it ends at the first NUL.
                found[key.group().lower()] = None if value is None else value.split("\0")[0]
    return found


_GIT_FALSE = frozenset({"false", "no", "off", "0", ""})


def _is_own_git_dir(git_dir: Path, root: Path) -> bool:
    """Whether *git_dir* (no ``commondir``) is *root*'s own Git directory: a submodule's,
    whose ``core.worktree`` resolves to *root* (relative to *git_dir*, as Git reads it),
    or one ``--separate-git-dir`` made, which sets no ``core.worktree``, holds ``HEAD``
    and ``objects/``, is not named ``.git`` (another checkout's) and is not bare.

    Raises :class:`UnreadGitConfigError` when its config is not fully read and
    evaluated: such a Git directory is never taken as this checkout's."""
    config = git_dir / "config"
    try:
        text = _read_whole_small(config)
    except FileNotFoundError:
        return False
    except OSError as exc:  # unread is unproven, never "not its own" (#7798)
        raise _denied_config(config, exc) from exc
    core = None if text is None else _core_settings(text)
    if not isinstance(core, dict):
        raise _unread_config(config, core)
    if "worktree" not in core:
        bare = core.get("bare", "false")
        return (
            (git_dir / "HEAD").is_file()
            and (git_dir / "objects").is_dir()
            and os.path.normcase(Path(os.path.realpath(git_dir)).name) != ".git"
            and bare is not None
            and bare.lower() in _GIT_FALSE
        )
    value = core["worktree"]
    if not value:
        return False
    try:
        return norm_path(git_dir / value) == norm_path(root)
    except (OSError, ValueError):
        return False


def _linked_worktree(candidate: Path, marker: Path) -> Path:
    """The Git directory a ``.git`` file names: one without ``commondir`` that is
    *candidate*'s own (a submodule's or a ``--separate-git-dir`` one) taken as it is,
    any other (a linked worktree's) proven to point back at *marker*; one with neither
    proof and no ``commondir`` is not this checkout's (:class:`ForeignGitDirError`),
    and one without ``commondir`` whose config is unread is refused first
    (:class:`UnreadGitConfigError`), whatever ``gitdir`` file it holds."""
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
    # An unread config is refused before the back-pointer: Git writes one only
    # beside commondir, so a non-linked Git directory's is hand-made (#7798).
    if not linked and _is_own_git_dir(target, candidate):
        return Path(os.path.realpath(target))
    try:
        back = norm_path(Path(read_small(target / "gitdir").strip()))
    except (OSError, ValueError):
        back = None
    if back == norm_path(marker):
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
            raise type(found)(*found.args)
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
    point back at it, a submodule at one whose ``core.worktree`` names it, or a
    ``--separate-git-dir`` checkout at its own non-bare Git directory. A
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
