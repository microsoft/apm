"""The project paths git ignores and does not track, for compile placement (#7446).

A generated folder such as ``public/`` exists in one checkout and not in another
(CI), so counting its files made ``apm compile`` place instructions differently
in each, and ``apm audit --ci`` (``agents-md-current``) judged a committed
AGENTS.md stale. Placement and coverage read these paths through
:meth:`CompileInventory.git_ignored`, so ``apm compile`` and the audit's dry-run
compile agree in every checkout. A tracked file is never listed, even inside an
ignored-looking folder. Outside git (or when git cannot answer) nothing is
ignored, so a project that is not a git repository compiles as before.

cost: one ``git ls-files`` spawn per compile that runs placement; wholly ignored
folders come back as one ``dir/`` entry, never one line per file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class GitIgnored:
    """Ignored, untracked paths relative to the compile root (POSIX parts)."""

    directories: frozenset[tuple[str, ...]] = frozenset()
    files: frozenset[tuple[str, ...]] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.directories or self.files)

    def covers_directory(self, parts: tuple[str, ...]) -> bool:
        """Whether the directory at *parts* is, or lies inside, an ignored folder."""
        return any(parts[:depth] in self.directories for depth in range(1, len(parts) + 1))

    def covers_file(self, parts: tuple[str, ...]) -> bool:
        """Whether the file at *parts* is ignored and untracked."""
        return parts in self.files or self.covers_directory(parts[:-1])


NOTHING_IGNORED = GitIgnored()


def git_ignored(root: Path) -> GitIgnored:
    """One batched ``git ls-files --others --ignored --exclude-standard --directory``.

    Paths are relative to *root* (git lists only what lies under it). Returns
    :data:`NOTHING_IGNORED` outside a git work tree, when git cannot run, or when
    *root* itself is ignored (a project inside an ignored folder keeps every file).
    """
    from apm_cli.install.overlay_state import git_run

    done = git_run(
        root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"
    )
    if done is None or done.returncode != 0:
        return NOTHING_IGNORED
    directories: set[tuple[str, ...]] = set()
    files: set[tuple[str, ...]] = set()
    for raw in done.stdout.split(b"\0"):
        if not raw:
            continue
        entry = raw.decode("utf-8", "surrogateescape")
        parts = PurePosixPath(entry).parts
        if not parts or parts == (".",) or ".." in parts:
            return NOTHING_IGNORED  # root itself ignored, or not under it: keep main's walk
        (directories if entry.endswith("/") else files).add(parts)
    return GitIgnored(frozenset(directories), frozenset(files))
