"""Helpers of :mod:`apm_cli.utils.git_env`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.utils.git_env`; behaviour is unchanged.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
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


# Provenance of APM's own helper fence: flattened config cannot tell it apart (#5740).
_HELPER_FENCE_INTENT_ENV = "APM_GIT_HELPER_FENCE_INTENT"


def fence_git_credential_helpers(env: dict[str, str]) -> None:
    """Disable native credential helpers as APM's own decision.

    The empty helper resets Git's list; the marker records that APM set it, so
    every later ``git_network_env`` pass keeps the fence even after the reset is
    flattened beside a user's own ``helper =`` / ``helper = <cmd>`` idiom (#5740).
    """
    _append_git_config_entry(env, "credential.helper", "")
    env[_HELPER_FENCE_INTENT_ENV] = "1"


def _ends_in_helper_reset(entries: Sequence[GitConfigEntry]) -> bool:
    """Git order: whether the command-scope helper list ends with an empty reset."""
    values = [e.value for e in entries if e.scope == "command" and _is_credential_helper_key(e.key)]
    return bool(values) and not values[-1].strip()


def git_helpers_fenced(env: Mapping[str, str]) -> bool:
    """Whether APM fenced native credential helpers for this env (marker or managed header)."""
    return (
        env.get(_HELPER_FENCE_INTENT_ENV) == "1"
        or env.get("APM_GIT_MANAGED_AUTH_INTENT") == "1"
        or any(
            _is_http_extraheader_key(env.get(f"GIT_CONFIG_KEY_{index}", ""))
            and env.get(f"GIT_CONFIG_VALUE_{index}", "").lower().startswith("authorization:")
            for index in range(_config_count(env))
        )
    )


def origin_credential_helpers(env: Mapping[str, str], origin: str) -> list[str]:
    """The helpers Git would run for *origin* under *env*'s flattened config.

    Git order with last-reset-wins: an empty value clears the list. Only
    ``credential.helper`` and ``credential.<url>.helper`` whose scheme, host
    and port equal *origin*'s and whose path prefixes it count; wildcard and
    parent-domain patterns are ignored. Empty when APM fenced the env (#5828).
    """
    if git_helpers_fenced(env) or env.get("GIT_CONFIG_PARAMETERS"):
        return []
    target = urlsplit(origin)
    active: list[str] = []
    for index in range(_config_count(env)):
        key = env.get(f"GIT_CONFIG_KEY_{index}", "")
        if not _is_credential_helper_key(key):
            continue
        scope = (
            key[len("credential.") : -len(".helper")] if key.lower() != "credential.helper" else ""
        )
        if scope and not _same_credential_origin(scope, target):
            continue
        value = env.get(f"GIT_CONFIG_VALUE_{index}", "")
        active = [*active, value] if value.strip() else []
    return active


def _config_count(env: Mapping[str, str]) -> int:
    try:
        return max(0, int(env.get("GIT_CONFIG_COUNT", "0") or "0"))
    except ValueError:
        return 0


def _same_credential_origin(scope: str, target) -> bool:
    parts = urlsplit(scope)
    if "*" in scope or not parts.hostname or parts.scheme.lower() != target.scheme.lower():
        return False
    if parts.hostname.lower() != (target.hostname or "").lower() or parts.port != target.port:
        return False
    prefix = parts.path.strip("/")
    path = target.path.strip("/")
    return not prefix or path == prefix or path.startswith(prefix + "/")


def drop_git_helper_fence_intent(env: dict[str, str]) -> None:
    """Forget an inherited APM helper fence before building a fresh attempt env."""
    env.pop(_HELPER_FENCE_INTENT_ENV, None)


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


def _askpass_is_intact(path: str) -> bool:
    """Owner, mode, file type and exact bytes, read without following a link."""
    if not askpass_is_private(path):
        return False
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    with os.fdopen(fd, "rb") as script:
        info = os.fstat(script.fileno())  # the file read, not whatever the path names now
        if not stat.S_ISREG(info.st_mode):
            return False
        if os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            return False
        return script.read(len(_NO_ANSWER_SCRIPT) + 1) == _NO_ANSWER_SCRIPT.encode("ascii")


def write_no_answer_askpass(directory: str, *, fresh: bool = False) -> str:
    """The exit-1 askpass in *directory*: reused when intact, else written anew.

    A replaced script (another program, a link, a loosened mode) is never
    used: a fresh one is staged (O_EXCL, 0700) and renamed over it. In a
    *fresh* private directory nothing can be there yet: the script is created
    in place (O_EXCL, so a planted entry fails closed) and verified through
    its own descriptor, with no path lookup.
    """
    path = os.path.join(directory, _NO_ANSWER_NAME)
    if not fresh and _askpass_is_intact(path):
        return path
    staged = path if fresh else os.path.join(directory, f".{_NO_ANSWER_NAME}.{os.urandom(8).hex()}")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o700)
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="") as script:
            script.write(_NO_ANSWER_SCRIPT)
            if os.name != "nt":
                os.fchmod(script.fileno(), 0o700)  # exact, whatever the umask cleared
                info = os.fstat(script.fileno())
                if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise OSError(f"the askpass at {staged} is not private")
        if not fresh:
            os.replace(staged, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise
    return path


def remove_no_answer_askpass(directory: str) -> None:
    """Remove the one script APM wrote and its private directory (no tree walk)."""
    with contextlib.suppress(OSError):
        os.unlink(os.path.join(directory, _NO_ANSWER_NAME))
    with contextlib.suppress(OSError):
        os.rmdir(directory)


# git's own line about APM's non-answering askpass: it names a private temp path
# and says nothing about the failure, so a diagnostic never quotes it.
_ASKPASS_NOISE_RE = re.compile(r"^[^\n]*unable to read askpass response from [^\n]*(?:\n|$)", re.M)


def without_askpass_noise(text: str) -> str:
    """*text* without git's "unable to read askpass response from <path>" lines."""
    stripped, count = _ASKPASS_NOISE_RE.subn("", text)
    return stripped.strip() if count else text
