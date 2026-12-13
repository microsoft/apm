"""Unit tests never reach the host's GitHub CLI or GitHub tokens.

``gh auth token`` answers from the ambient ``GH_TOKEN`` or the OS keychain, so a
unit test whose auth chain falls through to gh can receive a real credential
even after HOME is moved. Every unit test therefore runs with ``GH_CONFIG_DIR``
on an empty directory and without the GitHub token variables, and a spawn of a
``gh`` executable that the session's real PATH holds is refused (the caller sees
a missing gh) and fails the test. A stand-in ``gh`` a test writes still runs.
"""

from __future__ import annotations

import errno
import os
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

TOKEN_VARIABLES = ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN")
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


def _program(args, executable) -> str | None:
    if executable:
        return os.fsdecode(executable)
    if isinstance(args, (str, bytes)):
        words = shlex.split(os.fsdecode(args), posix=os.name != "nt")
        return words[0] if words else None
    first = next(iter(args), None)
    return None if first is None else os.fsdecode(first)


def spawned_real_gh(args, executable, env, real_gh: frozenset[str]) -> str | None:
    """The real gh path a ``Popen`` of *args* would run, or None."""
    program = _program(args, executable)
    if program is None:
        return None
    if os.path.dirname(program):
        resolved = program
    else:
        search = (os.environ if env is None else env).get("PATH", os.defpath)
        resolved = shutil.which(program, path=search)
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
    for name in TOKEN_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    execute_child = subprocess.Popen._execute_child

    def refuse_real_gh(popen, args, executable, *rest, **kwargs):
        env = rest[4] if len(rest) > 4 else kwargs.get("env")
        gh = spawned_real_gh(args, executable, env, real_gh)
        if gh is not None:
            attempts.append(f"{gh} {args!r}")
            raise FileNotFoundError(errno.ENOENT, "unit tests may not run the host gh CLI", gh)
        return execute_child(popen, args, executable, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "_execute_child", refuse_real_gh)
    yield attempts


def failure_message(attempts: list[str]) -> str:
    return "\n".join(
        [
            "[x] The test ran the host's gh CLI, which can answer with a real token:",
            *(f"    {attempt}" for attempt in attempts),
            "    Stub the gh call (resolve_credential_from_gh_cli) or put a stand-in "
            "gh on a PATH the test owns.",
        ]
    )
