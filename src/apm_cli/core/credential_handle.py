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
from urllib.parse import urlsplit

from .host_providers import bare_host

if TYPE_CHECKING:
    from .auth import AuthContext


_UNSET = object()


class CredentialHandle:
    """One resolution scope's credential, resolved at most once, on demand."""

    __slots__ = ("_ctx", "_lock", "_resolve")

    def __init__(self, resolve: Callable[[], Any]) -> None:
        self._resolve = resolve
        self._ctx: Any = _UNSET
        self._lock = threading.Lock()

    def peek(self) -> AuthContext | None:
        """The resolved context, or ``None``; never resolves a credential."""
        return None if self._ctx is _UNSET else self._ctx

    def context(self) -> AuthContext:
        """Resolve once (thread-safe) and return the same answer afterwards, even ``None``."""
        with self._lock:
            if self._ctx is _UNSET:
                self._ctx = self._resolve()
            return self._ctx


def origin_key(
    host: str | None,
    port: int | None,
    host_type: str,
    org: str | None,
    *,
    repo_path: str | None = None,
    remote_url: str | None = None,
) -> tuple[str, str, int | None, str, str]:
    """``(scheme, host, port, host_type, path)`` of the effective origin a credential serves.

    One command resolves at most once per key (AUTH D1 design 2(c)). The path
    is the repository path of *remote_url* (the effective URL) when given, else
    *repo_path*; a host-level request keys by its organisation instead, so a
    per-organisation token is never shared with another organisation.
    """
    scheme = "https"
    path = repo_path or ""
    if remote_url:
        parts = urlsplit(remote_url)
        scheme = (parts.scheme or "ssh").lower()
        path = parts.path if parts.scheme else remote_url.partition(":")[2]
    path = path.strip("/").removesuffix(".git").lower()
    if not path:
        path = "org:" + (org or "").lower()
    return scheme, bare_host(host or "").lower(), port, host_type, path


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


def detect_token_type(token: str) -> str:
    """Classify a token string by its prefix.

    Note: EMU (Enterprise Managed Users) tokens use standard PAT
    prefixes (``ghp_`` or ``github_pat_``).  There is no prefix that
    identifies a token as EMU-scoped -- that's a property of the
    account, not the token format.

    Prefix reference (docs.github.com):
    - ``github_pat_`` -> fine-grained PAT
    - ``ghp_``        -> classic PAT
    - ``ghu_``        -> OAuth user-to-server (e.g. ``gh auth login``)
    - ``gho_``        -> OAuth app token
    - ``ghs_``        -> GitHub App installation (server-to-server)
    - ``ghr_``        -> GitHub App refresh token
    """
    if token.startswith("github_pat_"):
        return "fine-grained"
    if token.startswith("ghp_"):
        return "classic"
    if token.startswith("ghu_"):
        return "oauth"
    if token.startswith("gho_"):
        return "oauth"
    if token.startswith("ghs_"):
        return "github-app"
    if token.startswith("ghr_"):
        return "github-app"
    return "unknown"
