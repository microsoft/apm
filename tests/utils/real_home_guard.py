"""Fail the test session when it changed the real home's harness directories (#5594).

``tests/conftest.py`` points ``HOME`` at a temporary directory, but a
subprocess, a ``pwd`` lookup or a cached home could still reach the real
one. :class:`RealHomeGuard` snapshots the real home before the session and
compares after it, on the xdist controller only (it starts before and ends
after every worker).

The guard only reads: ``lstat``, ``scandir`` and a read-only ``open`` to hash
the config files APM writes at each harness root. Below the subdirectories APM
deploys into (skills, agents, ..., ~/.apm/apm_modules) every entry is stat-ed
(mode, size, mtime_ns), so an in-place rewrite of a deployed file is caught;
nothing there is read. A harness's own state (session logs, caches) is not
walked. It never creates, writes or chmods anything, and its report names
paths only, never file contents.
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

# Files and deploy dirs watched under one root only: ~/.apm/config.json is APM's own
# config (apm_cli.config CONFIG_FILE), while ~/.copilot/config.json is CLI state.
_ROOT_CONFIG_FILES = {".apm": frozenset({"config.json"})}
_ROOT_DEPLOY_DIRS = {".apm": frozenset({"apm_modules"})}

# Bound on the entries recorded below one deploy dir; past it only the count is kept.
_MAX_TREE_ENTRIES = 50_000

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


def _record_tree(snapshot: Snapshot, root: str, name: str) -> None:
    """Stat every entry below a deploy dir (never following a link); no reads."""
    pending, recorded = [(root, name)], 0
    while pending:
        path, label = pending.pop()
        entries = _entries(path)
        if entries is None:
            snapshot[label] = ("unreadable",)
            continue
        for entry in entries:
            recorded += 1
            if recorded > _MAX_TREE_ENTRIES:
                snapshot[name] = ("truncated", _MAX_TREE_ENTRIES)
                return
            child = f"{label}/{entry.name}"
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                snapshot[child] = ("unreadable", exc.errno)
                continue
            if entry.is_dir(follow_symlinks=False):
                snapshot[child] = ("dir",)
                pending.append((entry.path, child))
            else:
                snapshot[child] = ("entry", info.st_mode, info.st_size, info.st_mtime_ns)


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
        config_files = CONFIG_FILES | _ROOT_CONFIG_FILES.get(relative, frozenset())
        deploy_dirs = DEPLOY_DIRS | _ROOT_DEPLOY_DIRS.get(relative, frozenset())
        for entry in entries:
            name = f"{relative}/{entry.name}"
            if entry.name in config_files:
                snapshot[name] = _file_state(entry.path)
            elif entry.name in deploy_dirs and entry.is_dir(follow_symlinks=False):
                snapshot[name] = ("dir",)
                _record_tree(snapshot, entry.path, name)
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
