"""The one owner of a git operation's own non-answering askpass folder (#6499).

Inside :func:`askpass_scope`, :func:`apm_cli.utils.git_env.non_answering_askpass`
returns a helper in a private (0700) folder under the APM temp root that the
block creates on first use and removes when it exits, on every path: return,
error, ``KeyboardInterrupt``. Outside a scope the per-process helper, removed
at exit, is unchanged and stays the backstop.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator
from contextvars import ContextVar

from .git_env_support import remove_no_answer_askpass, write_no_answer_askpass

# The open scope's folder and script, once created; None outside any scope.
_SCOPE: ContextVar[list[str] | None] = ContextVar("apm_askpass_scope", default=None)


@contextlib.contextmanager
def askpass_scope() -> Iterator[None]:
    """Give every askpass asked for in this block one folder, removed on exit."""
    if _SCOPE.get() is not None:  # nested: the outer block owns the folder
        yield
        return
    created: list[str] = []
    token = _SCOPE.set(created)
    try:
        yield
    finally:
        _SCOPE.reset(token)
        if created:
            remove_no_answer_askpass(created[0])


def scoped_askpass() -> str | None:
    """The open scope's askpass path, created on first use; None outside a scope."""
    created = _SCOPE.get()
    if created is None:
        return None
    if not created:
        from ..config import get_apm_temp_dir

        directory = os.path.abspath(tempfile.mkdtemp(prefix="apm-askpass-", dir=get_apm_temp_dir()))
        created.append(directory)  # recorded first: a failed write is still removed
    if len(created) == 1:
        created.append(write_no_answer_askpass(created[0], fresh=True))
    return created[1]
