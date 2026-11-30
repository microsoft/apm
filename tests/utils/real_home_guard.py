"""Fail the test session when it changed the real home's harness directories (#5594).

``tests/conftest.py`` points ``HOME`` at a temporary directory, but a
subprocess, a ``pwd`` lookup or a cached home could still reach the real
one. :class:`RealHomeGuard` snapshots the real home before the session and
compares after it, on the xdist controller only (it starts before and ends
after every worker).

The guard only reads: ``lstat``, ``scandir`` and a read-only ``open`` to hash
the config files APM writes. It never creates, writes or chmods anything, and
its report names paths only, never file contents.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

# Harness roots APM can deploy to at user scope, besides each target's user_root_dir.
_BASE_DIRS = (".apm", ".agents", ".claude", ".codex", ".copilot", ".cursor", ".gemini")
# Config files APM merges into a harness root (MCP, hooks, LSP, settings, manifests).
# A harness's own state files (for example ~/.copilot/config.json) are left out:
# a developer's running CLI rewrites them during the suite.
CONFIG_FILES = frozenset(
    {
        "apm-hooks.json",
        "apm.lock.yaml",
        "apm.yml",
        "config.toml",
        "config.yaml",
        "hooks.json",
        "lsp-config.json",
        "lsp.json",
        "mcp-config.json",
        "mcp.json",
        "mcp_config.json",
        "settings.json",
        "settings.local.json",
    }
)
# Subdirectories APM deploys primitives into; their entry names are recorded.
DEPLOY_DIRS = frozenset(
    {
        "agents",
        "commands",
        "extensions",
        "hooks",
        "instructions",
        "plugins",
        "prompts",
        "rules",
        "skills",
    }
)

Snapshot = dict[str, tuple]


def harness_dirs() -> tuple[str, ...]:
    """Home-relative harness roots: the base set plus every target's user root."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots = set(_BASE_DIRS)
    roots.update(
        profile.user_root_dir
        for profile in KNOWN_TARGETS.values()
        if profile.user_root_dir and not os.path.isabs(profile.user_root_dir)
    )
    return tuple(sorted(roots))


def _digest(path: str) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as handle:  # read-only
        for block in iter(lambda: handle.read(1 << 16), b""):
            sha.update(block)
    return sha.hexdigest()


def _file_state(path: str) -> tuple:
    try:
        info = os.lstat(path)
        digest = _digest(path) if os.path.isfile(path) else None
    except OSError as exc:
        return ("unreadable", exc.errno)
    return ("file", info.st_mtime_ns, info.st_size, digest)


def _entries(path: str) -> list[os.DirEntry] | None:
    try:
        with os.scandir(path) as listing:
            return list(listing)
    except OSError:
        return None


def take_snapshot(home: Path, dirs: Iterable[str]) -> Snapshot:
    """Existence of each harness root, its config files and its deployed entry names."""
    snapshot: Snapshot = {}
    for relative in dirs:
        root = os.path.join(home, relative)
        if not os.path.lexists(root):
            continue
        snapshot[relative] = ("dir",)
        entries = _entries(root)
        if entries is None:
            snapshot[relative] = ("unreadable",)
            continue
        for entry in entries:
            name = f"{relative}/{entry.name}"
            if entry.name in CONFIG_FILES:
                snapshot[name] = _file_state(entry.path)
            elif entry.name in DEPLOY_DIRS and entry.is_dir(follow_symlinks=False):
                listed = _entries(entry.path)
                names = None if listed is None else tuple(sorted(e.name for e in listed))
                snapshot[name] = ("entries", names)
    return snapshot


def changes(before: Mapping[str, tuple], after: Mapping[str, tuple]) -> list[str]:
    """Home-relative paths that appeared, disappeared or changed, with how."""
    found = []
    for path in sorted(set(before) | set(after)):
        if path not in before:
            found.append(f"~/{path} (created)")
        elif path not in after:
            found.append(f"~/{path} (removed)")
        elif before[path] != after[path]:
            found.append(f"~/{path} (changed)")
    return found


class RealHomeGuard:
    """pytest plugin: fail the session if it changed *home*'s harness directories."""

    def __init__(self, home: Path | None, dirs: Iterable[str] | None = None) -> None:
        self.home = home
        self.dirs = tuple(dirs) if dirs is not None else None
        self.before: Snapshot | None = None

    def _active(self, config: pytest.Config) -> bool:
        return self.home is not None and not hasattr(config, "workerinput")

    def _dirs(self) -> tuple[str, ...]:
        if self.dirs is None:
            self.dirs = harness_dirs()
        return self.dirs

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionstart(self, session: pytest.Session) -> None:
        if self._active(session.config):
            self.before = take_snapshot(self.home, self._dirs())

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if self.before is None or not self._active(session.config):
            return
        found = changes(self.before, take_snapshot(self.home, self._dirs()))
        if not found:
            return
        lines = [
            "[x] the test session changed the real home's harness directories "
            f"({self.home}); isolate the writer with a temporary HOME and COPILOT_HOME:",
            *(f"    {item}" for item in found),
        ]
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line("\n".join(lines), red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def real_home() -> Path | None:
    """The account's home from the OS, never from ``HOME`` (tests repoint it)."""
    if os.name == "nt":
        profile = os.environ.get("USERPROFILE")
        return Path(profile) if profile else None
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        return None
