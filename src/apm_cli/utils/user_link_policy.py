"""The user-scope link allowance shared by the link walk and deletion (#5578).

Kept dependency-free so both ``path_security`` (which writes through a
user's link at ``-g``) and ``file_ops`` (which never deletes through one)
can import it without a cycle.
"""

from __future__ import annotations

import contextvars
import errno
import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import ParamSpec, TypeVar

# The harness roots whose user-owned links a user-scope (-g) command writes
# through. Empty outside such a command: project scope, including a project
# rooted at HOME, refuses every link (#5587). Integration runs on the main
# thread, which is where the command enters this policy.
USER_LINK_ROOTS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "apm_user_link_roots", default=()
)

# APM's own state never goes through a link at any scope (R105/R111): a link
# with one of these names is refused even inside a harness root.
APM_OWN_STATE_NAMES = frozenset({"apm-hooks.json", "apm.lock.yaml"})

_P = ParamSpec("_P")
_R = TypeVar("_R")


def strict_user_links(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run *func* with no user-link allowance: a deletion never goes through a link (S113).

    Writing through a link the user owns is allowed at ``-g``; deleting
    through one never is, so a tree removal sees every link as a link.
    """

    @functools.wraps(func)
    def strict(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        token = USER_LINK_ROOTS.set(())
        try:
            return func(*args, **kwargs)
        finally:
            USER_LINK_ROOTS.reset(token)

    return strict


def package_source_reached(link: str) -> Path | None:
    """The ``apm.yml``, plugin ``plugin.json`` (an ``apm pack`` bundle or a plugin) or
    ``apm_modules`` tree *link* resolves into (#5648, #7259).

    HOME itself is excluded: a project may be rooted there. So is APM home: its
    ``apm.yml`` is the user manifest, not a package (#7284).
    """
    from apm_cli.core.scope import get_apm_home, manifest_file

    real = os.path.realpath(link)
    home = os.path.realpath(os.path.expanduser("~"))
    apm_home = os.path.realpath(get_apm_home())  # its apm.yml is the user manifest (#7284)
    current = real if os.path.isdir(real) else os.path.dirname(real)
    while current and current != home:
        if os.path.basename(current) == "apm_modules":
            return Path(current)
        if current != apm_home and manifest_file(Path(current)).is_file():
            return manifest_file(Path(current))
        if os.path.isfile(os.path.join(current, "plugin.json")):
            return Path(current) / "plugin.json"
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def preflight_region(
    absolute: str, home: str, roots: tuple[str, ...]
) -> Callable[[str], bool] | None:
    """Which components of *absolute* the preflight judges: those below HOME, or, for a
    path under a configured root outside HOME (a relocated ``COPILOT_HOME``), that root
    and everything below it. ``None`` when no user root holds the path."""
    if absolute.startswith(home):
        return lambda text: text.startswith(home)
    for root in roots:
        stem = root.rstrip(os.sep)
        if absolute.startswith(stem + os.sep):
            return lambda text, stem=stem: text == stem or text.startswith(stem + os.sep)
    return None


def unresolved_link_refusal(link: os.PathLike[str] | str, *, kind: str = "directory") -> str | None:
    """The refusal for a -g link that cannot be followed, or ``None`` when it resolves
    (#7279): the files APM placed through it cannot be reached, so a removal through it
    would only drop their record. A loop and a missing target resolve nowhere; any other
    error (a target folder without search permission) is named as itself. *kind* names
    what the link pointed at: a hooks ``directory``, or a merged config ``file`` (#7321)."""
    try:
        os.stat(link)
        return None
    except OSError as exc:
        code = exc.errno
    from apm_cli.utils.diagnostics import printable_ascii_text

    name = os.path.abspath(link)  # one shape at every root, default or relocated
    try:
        shown = printable_ascii_text(f"{name} -> {os.readlink(link)}")
    except OSError:
        shown = printable_ascii_text(name)
    if code in _NOWHERE_ERRNOS:  # the one "resolves nowhere" set (#7322)
        why = "it is a symlink loop" if code == errno.ELOOP else "its target does not exist"
    else:
        reason = printable_ascii_text(os.strerror(code) if code else "unknown error")
        return (
            f"Refusing to remove through the link {shown}: it cannot be followed "
            f"({errno.errorcode.get(code, 'errno ' + str(code))}: {reason}). Make its "
            "target reachable, then retry."
        )
    return (
        f"Refusing to remove through the link {shown}: it resolves nowhere ({why}). Point it "
        f"at the {kind} it named when APM installed through it, then retry."
    )


# A link "resolves nowhere" only for these errors: a loop or a missing target (#7322).
_NOWHERE_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


def resolves_nowhere(path: os.PathLike[str] | str) -> bool:
    """Whether *path* is a link that loops or names a missing target.

    Any other error following it (a target folder without search permission) is
    not "nowhere": the caller keeps its usual handling, which names that error.
    """
    if not os.path.islink(path):
        return False
    try:
        os.stat(path)
    except OSError as exc:
        return exc.errno in _NOWHERE_ERRNOS
    return False
