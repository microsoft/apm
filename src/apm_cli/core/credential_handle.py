"""Deferred, shared credential resolution for one origin (#5672).

Every caller that needs a credential for the same resolution scope receives
the same :class:`CredentialHandle`, so a dependency's validation, listing,
cache fetch, clone and file reads resolve that scope at most once. ``peek``
never resolves; ``context`` resolves on first use and only then. Anonymous-
first flows must not call ``context`` before their anonymous attempt: it is
reached only from an auth-first flow or after the same origin challenged.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .auth import AuthContext


class CredentialHandle:
    """One resolution scope's credential, resolved at most once, on demand."""

    __slots__ = ("_ctx", "_lock", "_resolve")

    def __init__(self, resolve: Callable[[], AuthContext]) -> None:
        self._resolve = resolve
        self._ctx: AuthContext | None = None
        self._lock = threading.Lock()

    def peek(self) -> AuthContext | None:
        """The resolved context, or ``None``; never resolves a credential."""
        return self._ctx

    def context(self) -> AuthContext:
        """Resolve once (thread-safe) and return the same context afterwards."""
        with self._lock:
            if self._ctx is None:
                self._ctx = self._resolve()
            return self._ctx


def shared_handle(
    handles: dict[Any, CredentialHandle],
    lock: threading.Lock,
    key: Any,
    resolve: Callable[[], AuthContext],
) -> CredentialHandle:
    """Return the one handle registered for *key*, creating it unresolved."""
    with lock:
        handle = handles.get(key)
        if handle is None:
            handle = handles[key] = CredentialHandle(resolve)
        return handle
