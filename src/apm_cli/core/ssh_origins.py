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
import os
import shutil
import tempfile
import threading
from urllib.parse import urlsplit

_ORIGINS: set[tuple[str, int]] = set()
_LOCK = threading.Lock()
_EMPTY_HOME: list[str] = []


# The default HTTPS port names an HTTPS origin whatever an ssh:// URL says.
_HTTPS_DEFAULT_PORT = 443


def _canonical_host(host: str) -> str:
    """One spelling of *host* for noting and lookup: case, IDNA, brackets, trailing dot."""
    text = host.strip().strip("[]").rstrip(".").lower()
    try:
        return text.encode("idna").decode("ascii")
    except UnicodeError:
        return text


def _key(host: str | None, port: int | None) -> tuple[str, int] | None:
    if not host or port is None:
        return None
    try:
        number = int(port)
    except (TypeError, ValueError):
        return None
    canonical = _canonical_host(host)
    if not canonical or number == _HTTPS_DEFAULT_PORT:
        return None
    return canonical, number


def note_ssh_origin(host: str | None, port: int | None) -> None:
    """Record that ``host:port`` was declared as an SSH origin.

    Port 443 is never recorded: it is the HTTPS origin's own port.
    """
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
    return is_ssh_host_port(parts.hostname, port)


def is_ssh_host_port(host: str | None, port: int | None) -> bool:
    """Whether ``host:port`` was declared as an SSH origin."""
    key = _key(host, port)
    if key is None:
        return False
    with _LOCK:
        return key in _ORIGINS


def isolate_home(env: dict[str, str]) -> None:
    """Point every home a Git-over-HTTPS child reads at one empty directory.

    libcurl reads ``~/.netrc`` (``$NETRC``, ``$CURL_HOME``, and on Windows
    ``%HOMEDRIVE%%HOMEPATH%`` when HOME is unset) and Git reads
    ``$XDG_CONFIG_HOME/git/config``; an anonymous request reads none of them.
    Only HTTPS children get this env; an SSH child keeps the user's home.
    """
    with _LOCK:
        if not _EMPTY_HOME:
            path = tempfile.mkdtemp(prefix="apm-anon-home-")
            atexit.register(shutil.rmtree, path, True)
            _EMPTY_HOME.append(path)
        home = _EMPTY_HOME[0]
    drive, rest = os.path.splitdrive(home)
    env["HOME"] = home
    env["USERPROFILE"] = home
    env["HOMEDRIVE"] = drive
    env["HOMEPATH"] = rest
    env["XDG_CONFIG_HOME"] = home
    env.pop("NETRC", None)
    env.pop("CURL_HOME", None)
