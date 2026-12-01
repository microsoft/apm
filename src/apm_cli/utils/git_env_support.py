"""Helpers of :mod:`apm_cli.utils.git_env`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.utils.git_env`; behaviour is unchanged.
"""

from __future__ import annotations

import contextlib
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit


def _run_git_config(
    command: Sequence[str],
    *,
    capture_output: bool,
    check: bool,
    cwd: str | None,
    env: dict[str, str],
    timeout: int,
) -> subprocess.CompletedProcess[bytes]:
    """Run config inspection independently from mocked network subprocesses."""
    del capture_output, check
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _is_http_extraheader_key(key: str) -> bool:
    """Return whether *key* is an unscoped or URL-scoped extraHeader."""
    normalized = key.lower()
    return normalized == "http.extraheader" or (
        normalized.startswith("http.") and normalized.endswith(".extraheader")
    )


def _is_credential_helper_key(key: str) -> bool:
    """Return whether *key* configures a native Git credential helper."""
    normalized = key.lower()
    return normalized == "credential.helper" or (
        normalized.startswith("credential.") and normalized.endswith(".helper")
    )


class _GitProgress(Protocol):
    """Git progress callback consumed by the clone subprocess adapter."""

    def new_message_handler(self) -> Callable[[str], None]:
        """Return a callback that parses one Git progress line."""


@dataclass(frozen=True)
class GitConfigEntry:
    """One flattened effective Git configuration entry."""

    scope: str
    key: str
    value: str = field(repr=False)  # may carry an extraheader credential


@dataclass(frozen=True)
class _GitConfigSnapshot:
    """Configuration facts validated for one Git child."""

    entries: tuple[GitConfigEntry, ...] = field(repr=False)
    rewrites: tuple[tuple[str, str], ...] = field(repr=False)
    http_headers: tuple[GitConfigEntry, ...] = field(repr=False)


@dataclass(frozen=True)
class _GitAuthFence:
    """Auth config selected by APM for one effective HTTP remote."""

    remote_url: str
    reset_headers: bool
    suppress_helpers: bool
    safe_headers: tuple[str, ...]
    managed_header: str | None


def _url_origin(url: str) -> tuple[str, str, int | None]:
    """Return a normalized HTTP(S) origin tuple."""
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    port = parsed.port
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, (parsed.hostname or "").lower(), port


def _append_git_config_entry(env: dict[str, str], key: str, value: str) -> None:
    """Append one process-scoped Git config entry."""
    try:
        count = max(0, int(env.get("GIT_CONFIG_COUNT", "0") or "0"))
    except ValueError:
        count = 0
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    env[f"GIT_CONFIG_KEY_{count}"] = key
    env[f"GIT_CONFIG_VALUE_{count}"] = value


def _is_scope_sensitive_network_config(entry: GitConfigEntry) -> bool:
    """Return whether one local entry can affect the validated network child."""
    normalized = entry.key.lower()
    return normalized.startswith("http.") or (
        normalized.startswith("url.") and normalized.endswith(".insteadof")
    )


def _has_scope_sensitive_network_config(snapshot: _GitConfigSnapshot) -> bool:
    """Return whether materialization must be revalidated with repository config."""
    return any(
        entry.scope in {"local", "worktree"} and _is_scope_sensitive_network_config(entry)
        for entry in snapshot.entries
    )


def git_long_paths_args() -> list[str]:
    """Return ``-c core.longpaths=true`` on Windows, ``[]`` elsewhere.

    Windows enforces a 260-character ``MAX_PATH`` limit by default,
    which the GitCache's deeply-nested ``checkouts_v1/<shard>/<sha>/
    <variant>.incomplete.<pid>.<ns>/`` layout can exceed during
    ``git clone`` -- git fails with ``Filename too long`` while
    creating ``.git/hooks/`` files. Setting ``core.longpaths=true``
    via ``-c`` opts that single subprocess into the long-path API
    without mutating the user's global gitconfig. The flag is a
    no-op on POSIX so callers can prepend it unconditionally.
    """
    if os.name == "nt":
        return ["-c", "core.longpaths=true"]
    return []


_NO_ANSWER_NAME = "no-answer.cmd" if sys.platform == "win32" else "no-answer"
_NO_ANSWER_SCRIPT = "@exit /b 1\r\n" if sys.platform == "win32" else "#!/bin/sh\nexit 1\n"


def askpass_is_private(path: str, *, directory: bool = False) -> bool:
    """*path* is a real (unlinked) file or directory only this account can change."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        return False
    if os.name == "nt":
        return True
    return info.st_uid == os.geteuid() and not info.st_mode & 0o077


def askpass_state_dir() -> str | None:
    """APM's own askpass directory (``APM_HOME/askpass``, 0700), or None if unusable.

    Never under a project or the working directory.
    """
    from apm_cli.core.scope import ensure_apm_home

    try:
        directory = os.path.join(os.fspath(ensure_apm_home()), "askpass")
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
        else:
            os.chmod(directory, 0o700)  # exact, whatever bits the umask cleared
    except (OSError, ValueError):
        return None
    return directory if askpass_is_private(directory, directory=True) else None


def write_no_answer_askpass(directory: str) -> str:
    """The exit-1 askpass in *directory*: reused when intact, else written anew."""
    path = os.path.join(directory, _NO_ANSWER_NAME)
    if askpass_is_private(path):
        with contextlib.suppress(OSError, UnicodeDecodeError):
            with open(path, encoding="ascii", newline="") as script:
                if script.read() == _NO_ANSWER_SCRIPT:
                    return path
    staged = os.path.join(directory, f".{_NO_ANSWER_NAME}.{os.urandom(8).hex()}")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="") as script:
            script.write(_NO_ANSWER_SCRIPT)
        os.chmod(staged, 0o700)
        os.replace(staged, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise
    return path
