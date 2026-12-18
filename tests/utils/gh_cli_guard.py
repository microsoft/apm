"""Unit tests never reach the host's GitHub CLI or GitHub tokens.

``gh auth token`` answers from the ambient ``GH_TOKEN`` or the OS keychain, so a
unit test whose auth chain falls through to gh can receive a real credential
even after HOME is moved. Every unit test therefore runs with ``GH_CONFIG_DIR``
on an empty directory and without any credential variable APM reads (the
families come from the auth owners, so a new one is scrubbed too), and a spawn of a
``gh`` executable that the session's real PATH holds is refused: the caller sees
a missing gh on every host, so no real gh runs and results do not depend on
whether the machine has a logged-in gh. A stand-in ``gh`` a test writes still runs.
A unit test that genuinely needs the real gh and its credentials carries the
``host_gh_cli`` marker; nothing applies it by default.
"""

from __future__ import annotations

import errno
import functools
import os
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

OPT_OUT_MARKER = "host_gh_cli"
_GH_NAMES = ("gh", "gh.exe")


def real_gh_executables(path: str | None) -> frozenset[str]:
    """Real paths of every ``gh`` on *path*, in every entry, not just the first."""
    found = set()
    for entry in (path or "").split(os.pathsep):
        for name in _GH_NAMES:
            candidate = os.path.join(entry, name)
            if entry and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                found.add(os.path.realpath(candidate))
    return frozenset(found)


@functools.cache
def credential_families() -> tuple[frozenset[str], tuple[str, ...]]:
    """Every credential variable name and name prefix the auth owners read."""
    from apm_cli.core import auth, catalog_credentials
    from apm_cli.core.token_manager import GitHubTokenManager
    from apm_cli.utils import git_env

    names = set(git_env._GIT_CHILD_TOKEN_ENV_NAMES) | set(auth._GITHUB_CLASS_ENV_TOKEN_NAMES)
    for table in (GitHubTokenManager.TOKEN_PRECEDENCE, GitHubTokenManager.RUNTIME_ENV_VARS):
        for variables in table.values():
            names.update(variables)
    prefixes = (
        *git_env._GIT_CHILD_TOKEN_ENV_PREFIXES,
        auth._GITHUB_CLASS_ENV_TOKEN_PREFIX,
        catalog_credentials.TOKEN_PREFIX,
        catalog_credentials.USER_PREFIX,
        catalog_credentials.PASS_PREFIX,
    )
    return frozenset(names), tuple(sorted(set(prefixes)))


def credential_variables(environ) -> list[str]:
    """The credential variables present in *environ*."""
    names, prefixes = credential_families()
    return sorted(key for key in environ if key in names or key.startswith(prefixes))


def _program(args, executable) -> str | None:
    if executable:
        return os.fsdecode(executable)
    if isinstance(args, (str, bytes)):
        words = shlex.split(os.fsdecode(args), posix=os.name != "nt")
        return words[0] if words else None
    first = next(iter(args), None)
    return None if first is None else os.fsdecode(first)


def _posix_search(program: str, path: str, base: str) -> str | None:
    """execvp's search: each PATH entry, a relative (or empty) one under the child's cwd."""
    for entry in path.split(os.pathsep):
        candidate = os.path.join(base, entry, program)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def spawned_real_gh(args, executable, env, cwd, real_gh: frozenset[str]) -> str | None:
    """The real gh path a ``Popen`` of *args* would run, or None.

    POSIX resolves a relative program, and relative PATH entries, against the
    child's *cwd*; Windows resolves them against the parent's directory and
    searches the way ``shutil.which`` does.
    """
    program = _program(args, executable)
    if program is None:
        return None
    windows = os.name == "nt"
    base = os.getcwd() if windows or cwd is None else os.fsdecode(cwd)
    search = (os.environ if env is None else env).get("PATH", os.defpath)
    if os.path.dirname(program):
        resolved = os.path.join(base, program)
    elif windows:
        resolved = shutil.which(program, path=search)
    else:
        resolved = _posix_search(program, search, base)
    if resolved is None:
        return None
    resolved = os.path.realpath(resolved)
    return resolved if resolved in real_gh else None


@contextmanager
def host_gh_refused(
    monkeypatch: pytest.MonkeyPatch, real_gh: frozenset[str], config_dir: Path
) -> Iterator[list[str]]:
    """Isolate gh for one test; yield the real gh spawns it attempted."""
    attempts: list[str] = []
    monkeypatch.setenv("GH_CONFIG_DIR", str(config_dir))
    for name in credential_variables(os.environ):
        monkeypatch.delenv(name)
    execute_child = subprocess.Popen._execute_child

    def refuse_real_gh(popen, args, executable, *rest, **kwargs):
        cwd = rest[3] if len(rest) > 3 else kwargs.get("cwd")
        env = rest[4] if len(rest) > 4 else kwargs.get("env")
        gh = spawned_real_gh(args, executable, env, cwd, real_gh)
        if gh is not None:
            attempts.append(f"{gh} {args!r}")
            raise FileNotFoundError(errno.ENOENT, "unit tests may not run the host gh CLI", gh)
        return execute_child(popen, args, executable, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "_execute_child", refuse_real_gh)
    yield attempts
