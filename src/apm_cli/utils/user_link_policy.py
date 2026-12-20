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
    if code == errno.ELOOP:
        why = "it is a symlink loop"
    elif code in (errno.ENOENT, errno.ENOTDIR):
        why = "its target does not exist"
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
