"""Origins whose port was declared by an ssh:// source (#7253).

A dependency or marketplace declared over SSH with an explicit port names an SSH
port. The documented ``--allow-protocol-fallback`` clone retries over HTTPS on that
same port, and nothing names that origin as an HTTPS one, so every HTTPS request
to it goes anonymously: :func:`core.host_providers.git_transport_policy` and the
auth chain consult :func:`is_ssh_origin` before attaching anything.

The set is process-wide: one CLI command parses its sources before any network
access, and every parse of an ``ssh://host:port`` source notes its origin here.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
import threading
from urllib.parse import urlsplit

_ORIGINS: set[tuple[str, int]] = set()
_LOCK = threading.Lock()
_EMPTY_HOME: list[str] = []


def _key(host: str | None, port: int | None) -> tuple[str, int] | None:
    if not host or port is None:
        return None
    return host.strip().lower().rstrip("."), int(port)


def note_ssh_origin(host: str | None, port: int | None) -> None:
    """Record that ``host:port`` was declared as an SSH origin."""
    key = _key(host, port)
    if key is not None:
        with _LOCK:
            _ORIGINS.add(key)


def is_ssh_origin(url: str | None) -> bool:
    """Whether the http(s) *url* targets an origin declared as SSH."""
    if not url:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in {"http", "https"}:
        return False
    key = _key(parts.hostname, port)
    with _LOCK:
        return key is not None and key in _ORIGINS


def is_ssh_host_port(host: str | None, port: int | None) -> bool:
    """Whether ``host:port`` was declared as an SSH origin."""
    key = _key(host, port)
    with _LOCK:
        return key is not None and key in _ORIGINS


def isolate_home(env: dict[str, str]) -> None:
    """Point HOME (and USERPROFILE) of a Git child at one empty directory.

    libcurl reads ``~/.netrc`` on its own; an anonymous request must not.
    """
    with _LOCK:
        if not _EMPTY_HOME:
            path = tempfile.mkdtemp(prefix="apm-anon-home-")
            atexit.register(shutil.rmtree, path, True)
            _EMPTY_HOME.append(path)
        home = _EMPTY_HOME[0]
    env["HOME"] = home
    env["USERPROFILE"] = home
