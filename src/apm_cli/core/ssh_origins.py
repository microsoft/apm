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
import ipaddress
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
    """One spelling of *host* for noting and lookup: case, IDNA, brackets, trailing dot,
    and one form per IP address (``::1`` and ``0:0:0:0:0:0:0:1`` are one origin)."""
    text = host.strip().strip("[]").rstrip(".").lower()
    try:
        return ipaddress.ip_address(text).compressed
    except ValueError:
        pass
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


# Repositories an explicit SSH command-line source named this run (#7482):
# (host, port, repository) -> SSH user. apm.yml records them as shorthand
# (req-mf-009), so the install that reads it back still starts over SSH.
_SSH_SOURCES: dict[tuple[str, int | None, str], str] = {}


def _source_key(host: str | None, port: int | None, repo_url: str | None):
    if not host or not repo_url:
        return None
    from apm_cli.models.dependency.identity import normalize_package_repo_url

    # The host decides path casing: GitHub folds it, an unknown git host may not.
    repo = normalize_package_repo_url(repo_url.strip("/"), host=host)
    return _canonical_host(host), port, repo


def note_ssh_source(dep_ref) -> None:
    """Record a command-line dependency declared over SSH (``ssh://`` or ``user@host:``)."""
    if (getattr(dep_ref, "explicit_scheme", None) or "").lower() != "ssh":
        return
    key = _source_key(
        getattr(dep_ref, "host", None), getattr(dep_ref, "port", None), dep_ref.repo_url
    )
    if key is not None:
        with _LOCK:
            _SSH_SOURCES[key] = dep_ref.ssh_user or "git"


def noted_ssh_source(dep_ref):
    """*dep_ref* as the SSH command-line source of this run that named it, or None (#7482)."""
    from dataclasses import is_dataclass, replace

    if getattr(dep_ref, "explicit_scheme", None) or not is_dataclass(dep_ref):
        return None
    user = noted_ssh_user(dep_ref.host, dep_ref.port, dep_ref.repo_url)
    if user is None or dep_ref.is_azure_devops():
        return None
    return replace(dep_ref, explicit_scheme="ssh", ssh_user=user, transport_unknown=False)


def forget_ssh_sources() -> None:
    """Start a new run's record of SSH command-line sources.

    The invocation boundary (``invocation_memo.invocation_scope``) calls it when a
    command ends, so a later command in the same process never inherits them.
    """
    with _LOCK:
        _SSH_SOURCES.clear()


def noted_ssh_user(host: str | None, port: int | None, repo_url: str | None) -> str | None:
    """The SSH user of a repository an SSH command-line source named this run, or None.

    While invocations overlap no run may read another's notes (the invocation memo's
    rule, #6940 review): each falls back to its own preference.
    """
    from apm_cli.core.invocation_memo import invocation_overlapped

    if not _SSH_SOURCES or invocation_overlapped():
        return None
    key = _source_key(host, port, repo_url)
    if key is None:
        return None
    with _LOCK:
        user = _SSH_SOURCES.get(key)
    # An invocation that began while this one waited for the lock may have noted it.
    return None if invocation_overlapped() else user


# Git config keys whose values are paths a child resolves against HOME.
_PATH_CONFIG_SUFFIXES = (".sslcainfo", ".sslcapath", ".sslcert", ".sslkey")


def _expand_inherited_paths(env: dict[str, str], home: str | None) -> None:
    """Resolve ``~`` in inherited path-type Git config values against the real *home*.

    The values were read from the user's own config; the isolated child would
    otherwise resolve ``~/certs/corp.pem`` inside the empty home and lose TLS trust.
    """
    try:
        count = max(0, int(env.get("GIT_CONFIG_COUNT", "0") or "0"))
    except ValueError:
        return
    for index in range(count):
        key = env.get(f"GIT_CONFIG_KEY_{index}", "").lower()
        value = env.get(f"GIT_CONFIG_VALUE_{index}", "")
        if not key.endswith(_PATH_CONFIG_SUFFIXES) or not value.startswith("~"):
            continue
        head, separator, rest = value[1:].partition("/")
        if head == "" and home:
            env[f"GIT_CONFIG_VALUE_{index}"] = os.path.join(home, rest) if separator else home
        else:
            env[f"GIT_CONFIG_VALUE_{index}"] = os.path.expanduser(value)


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
    _expand_inherited_paths(env, env.get("HOME") or os.path.expanduser("~"))
    drive, rest = os.path.splitdrive(home)
    env["HOME"] = home
    env["USERPROFILE"] = home
    env["HOMEDRIVE"] = drive
    env["HOMEPATH"] = rest
    env["XDG_CONFIG_HOME"] = home
    env.pop("NETRC", None)
    env.pop("CURL_HOME", None)
