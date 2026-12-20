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
