"""Which personal paths a git ignore negation re-includes, asked before any write (#6608 C3d).

A ``.gitignore`` negation outranks git's exclude file, so the exclude line APM
publishes for a personal file cannot keep such a path out of git: the personal
writer withholds it (spec clause (e)). The question is asked of ONE
``git check-ignore --stdin -z -v -n`` per run and project, started on the run's first
personal write and fed one path per write: no spawn without a personal target.

The answer does not wait for this run's exclude block: that block only adds exact,
positive lines for these paths, so the path is ignored once it is published unless
a rule git ranks at least as high re-includes it, a negation in a ``.gitignore`` or
in the exclude file itself. The global excludes file ranks below the block, so
the probe runs without it (``core.excludesFile=``) and never names its rules.
"""

from __future__ import annotations

import os
import subprocess
import threading
import weakref
from pathlib import Path

from apm_cli.install.overlay_state import git_run

_MEMO = "overlay-check-ignore-stream"
#: What :func:`negating_rule` answers when git cannot say (an error, a stopped stream,
#: unparseable output): the path may be negated, so the personal write is withheld.
CANNOT_SAY = ("", "", "")


class _Stream:
    """One live ``check-ignore`` for a project; ``None`` answers when git cannot say."""

    def __init__(self, project_root: Path) -> None:
        from apm_cli.cache.cached_repo import inert_git_args
        from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

        self._lock = threading.Lock()
        self._answers: dict[str, tuple[str, str, str] | None] = {}
        try:  # git missing from PATH is "git cannot say", never a failed install
            command = [get_git_executable(), *inert_git_args(), "-c", "core.excludesFile="]
            self._proc: subprocess.Popen | None = subprocess.Popen(
                [*command, "-C", str(project_root), "check-ignore", "--stdin", "-z", "-v", "-n"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=git_subprocess_env(),
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            self._proc = None
        weakref.finalize(self, _close, self._proc)

    def rule(self, rel_path: str) -> tuple[str, str, str] | None:
        """Git's deciding rule ``(source, line, pattern)``; empty fields when none."""
        with self._lock:
            if rel_path not in self._answers:
                self._answers[rel_path] = self._ask(rel_path)
            return self._answers[rel_path]

    def _ask(self, rel_path: str) -> tuple[str, str, str] | None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            return None
        try:
            proc.stdin.write(rel_path.encode("utf-8") + b"\0")
            proc.stdin.flush()
            fields = [_field(proc.stdout) for _ in range(4)]
        except (OSError, ValueError, EOFError):
            _close(proc)
            self._proc = None
            return None
        return fields[0], fields[1], fields[2]


def _field(stream) -> str:
    chunk = bytearray()
    while (byte := stream.read(1)) != b"\0":
        if not byte:
            raise EOFError("git check-ignore stopped answering")
        chunk += byte
    return chunk.decode("utf-8", errors="replace")


def _close(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if proc.stdin is not None:
            proc.stdin.close()
        proc.wait(timeout=30)
    except (OSError, ValueError, subprocess.SubprocessError):
        proc.kill()
    finally:
        if proc.stdout is not None:
            proc.stdout.close()


def negating_rule(project_root: Path, rel_path: str) -> tuple[str, str, str] | None:
    """The negation that keeps *rel_path* stageable past the personal exclude block,
    :data:`CANNOT_SAY` when git cannot answer (it may be negated: withheld, #6613), or
    ``None`` (no negation, or outside an invocation)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is None:
        return None
    key = os.fspath(project_root)
    if key not in memo:
        memo[key] = _Stream(project_root)
    rule = memo[key].rule(rel_path)
    if rule is None:
        return CANNOT_SAY
    return rule if rule[2].startswith("!") else None


def published_negations(project_root: Path, paths: list[str]) -> dict | None:
    """The negating rule (or ``None``) for each of *paths*, from this run's pre-write
    probe, which then ends; ``None`` when no personal write started one. Its view
    predates this run's exclude block, so only a negation counts (module docstring)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    stream = memo.pop(os.fspath(project_root), None) if memo is not None else None
    if stream is None:
        return None
    found = {path: stream.rule(path) for path in paths}
    _close(stream._proc)
    return {
        path: rule if rule and rule[2].startswith("!") else None for path, rule in found.items()
    }


def _effectively_ignored(project_root: Path, candidates: list[str]) -> frozenset[str]:
    """The *candidates* git itself ignores (#6608 _heD): an exclude line is not proof, as
    a ``.gitignore`` negation or a force-added (tracked) path keeps it while git stages
    the file. Any failure counts none."""
    rules = ignore_rules(project_root, candidates) or {}
    return frozenset(name for name in candidates if not stageable_rule(rules.get(name)))


def stageable_rule(rule: tuple[str, str, str] | None) -> bool:
    """Whether git would stage a path whose last matching ignore *rule* this is."""
    return rule is None or not rule[2] or rule[2].startswith("!")


def ignore_rules(project_root: Path, candidates: list[str]) -> dict | None:
    """Git's last matching ignore rule ``(source, line, pattern)`` for each candidate,
    empty fields when none matches or git tracks it; ``None`` when git cannot say.
    One batched ``check-ignore`` per invocation and candidate set (#6608 _heD, C3d)."""
    if not candidates:
        return {}
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("overlay-check-ignore")
    key = (os.fspath(project_root), tuple(candidates))
    if memo is not None and key in memo:
        return memo[key]
    # The paths go through stdin, NUL-separated: no command-line limit (Windows argv).
    stdin = b"".join(name.encode("utf-8") + b"\0" for name in candidates)
    done = git_run(project_root, "check-ignore", "--stdin", "-z", "-v", "-n", stdin=stdin)
    found: dict | None = None  # unknown: the checks report the files
    if done is not None and done.returncode in (0, 1):
        fields = done.stdout.decode("utf-8", errors="replace").split("\0")
        found = {fields[i + 3]: tuple(fields[i : i + 3]) for i in range(0, len(fields) - 3, 4)}
    if memo is not None:
        memo[key] = found
    return found
