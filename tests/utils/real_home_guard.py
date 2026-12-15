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
nothing there is read. A deploy dir or entry that is a link (a dotfiles-managed
``~/.claude/skills``) is also judged at its resolved real path, so a write
through the link is caught. An adapter config outside the home
(``$XDG_CONFIG_HOME``, ``%LOCALAPPDATA%``) is watched at its absolute path.
A harness's own state (session logs, caches) is not walked. It never creates,
writes or chmods anything, and its report names paths only, never file contents.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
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


def deploy_dir_names() -> frozenset[str]:
    """DEPLOY_DIRS plus the first subdir of every target's primitive (one owner).

    Kiro's ``steering`` and Windsurf's ``workflows`` come from
    ``KNOWN_TARGETS``, so a new target's deploy dir is watched without an edit.
    """
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = set(DEPLOY_DIRS)
    for profile in KNOWN_TARGETS.values():
        overrides = profile.user_primitive_overrides or {}
        for mapping in (*profile.primitives.values(), *overrides.values()):
            if mapping.subdir:
                names.add(mapping.subdir.split("/")[0])
    return frozenset(names)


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


# Harness state files APM merges one section into: only that section is hashed, so
# the harness rewriting its own state (Claude Code updates ~/.claude.json) is ignored.
_STATE_FILE_SECTIONS = {".claude.json": "mcpServers"}


def _watch_key(path: Path, scratch: Path) -> str | None:
    """*path* home-relative when below the scratch HOME, absolute when outside it."""
    if not path.is_absolute():
        return None
    for base in (scratch, scratch.resolve()):  # some adapters return a realpath
        if path.is_relative_to(base):
            relative = path.relative_to(base).as_posix()
            return None if relative.startswith("project/") else relative  # project fallback
    return str(path)


# Roots some adapters resolve outside HOME; the session repoints them to the
# temporary home, so the guard resolves its watch with the values taken first.
REAL_ROOT_VARIABLES = ("LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME")


def real_root_env() -> dict[str, str | None]:
    """The account's own adapter roots, read before the session repoints them."""
    return {key: os.environ.get(key) for key in REAL_ROOT_VARIABLES}


def adapter_config_paths(root_env: dict[str, str | None] | None = None) -> tuple[str, ...]:
    """User-scope MCP config paths of every client adapter (one owner).

    Resolved against a throwaway HOME, so nothing real is touched and the paths
    follow each adapter's own ``peek_config_path`` (and ``get_legacy_config_path``,
    which migration still rewrites). A path below that HOME is returned
    home-relative; one an adapter roots outside it (``$XDG_CONFIG_HOME``,
    ``%LOCALAPPDATA%``) is real wherever HOME points, so it is returned absolute.
    ``MCP_REGISTRY_*`` is cleared meanwhile: a bad registry URL must not make an
    adapter fail to construct and silently drop its paths from the watch.
    """
    import shutil
    import tempfile

    from apm_cli.factory import ClientFactory

    scratch = Path(tempfile.mkdtemp(prefix="apm-guard-home-"))
    roots = dict(root_env or {})
    keys = (
        "HOME",
        "USERPROFILE",
        *roots,
        *(k for k in os.environ if k.startswith("MCP_REGISTRY")),
    )
    saved = {key: os.environ.get(key) for key in keys}
    for key in keys:
        os.environ.pop(key, None)
    os.environ.update({key: value for key, value in roots.items() if value})
    os.environ["HOME"] = str(scratch)
    if os.name == "nt":
        os.environ["USERPROFILE"] = str(scratch)
    paths = set()
    try:
        for client in sorted(ClientFactory.supported_clients()):
            try:
                adapter = ClientFactory.create_client(
                    client, project_root=scratch / "project", user_scope=True
                )
            except Exception:  # an adapter that cannot resolve here has no user file
                continue
            lookups = [adapter.peek_config_path]
            legacy = getattr(adapter, "get_legacy_config_path", None)
            if callable(legacy):
                lookups.append(legacy)
            for lookup in lookups:
                # Each path is resolved on its own: one that cannot resolve (a
                # relative XDG_DATA_HOME breaks only the legacy one) never drops
                # the others from the watch.
                try:
                    value = lookup()
                except Exception:
                    continue
                key = _watch_key(Path(value), scratch) if value else None
                if key is not None:
                    paths.add(key)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(scratch, ignore_errors=True)
    return tuple(sorted(paths))


def _read_regular(path: str):
    """Open *path* read-only and non-blocking, only as a regular file.

    The guard's own read (no product helper): a link is judged at its resolved
    target, as before, so a dotfiles-linked config is still hashed. The target
    must be a regular file by ``stat`` before it is opened, and again on the
    descriptor; it is opened ``O_NONBLOCK`` (and ``O_NOFOLLOW``: the resolved
    path has no final link). A FIFO, socket or device raises ``OSError`` and is
    recorded as unreadable; it is never opened blocking.
    """
    real = os.path.realpath(path)
    if not stat.S_ISREG(os.stat(real).st_mode):
        raise OSError(errno.EINVAL, "not a regular file", path)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(real, flags | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _section_digest(path: str, section: str) -> str:
    import json

    with _read_regular(path) as handle:  # read-only
        data = json.loads(handle.read().decode("utf-8"))
    value = data.get(section) if isinstance(data, dict) else None
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _config_state(home: Path, relative: str) -> tuple | None:
    path = os.path.join(home, relative)
    if not os.path.lexists(path):
        return None
    section = _STATE_FILE_SECTIONS.get(relative)
    if section is None:
        return _file_state(path)
    try:
        return ("section", section, _section_digest(path, section))
    except (OSError, ValueError) as exc:
        return ("unreadable", getattr(exc, "errno", None))


def _digest(path: str) -> str:
    sha = hashlib.sha256()
    with _read_regular(path) as handle:  # read-only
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


def _linked_dir(path: str) -> str | None:
    """The resolved real path of a link to a directory, else ``None``."""
    if not os.path.islink(path):
        return None
    real = os.path.realpath(path)
    return real if os.path.isdir(real) else None


def _entry_state(path: str, info: os.stat_result) -> tuple[tuple, str | None]:
    """An entry's lstat state; a link adds its text and its target's stat.

    Returns the state and, for a link to a directory, the real path to walk,
    so a write through any link (dotfiles-managed or not) shows.
    """
    state: tuple = ("entry", info.st_mode, info.st_size, info.st_mtime_ns)
    if not stat.S_ISLNK(info.st_mode):
        return state, None
    try:
        state += (os.readlink(path),)
        real = os.path.realpath(path)
        target = os.stat(real)
    except OSError as exc:
        return (*state, ("dangling", exc.errno)), None
    if stat.S_ISDIR(target.st_mode):
        return state, real
    return (*state, (target.st_mode, target.st_size, target.st_mtime_ns)), None


def _record_tree(snapshot: Snapshot, root: str, name: str) -> None:
    """Stat every entry below a deploy dir; no reads.

    An entry is stat-ed itself, never through a link; a link is also judged at
    its resolved real path: a directory is walked there (each real directory
    once) and a file's stat is recorded, so a write through the link shows.
    """
    pending, recorded = [(os.path.realpath(root), name)], 0
    walked: set[str] = set()
    while pending:
        path, label = pending.pop()
        if path in walked:
            continue
        walked.add(path)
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
                pending.append((os.path.realpath(entry.path), child))
                continue
            snapshot[child], real = _entry_state(entry.path, info)
            if real is not None:
                pending.append((real, child))


def take_snapshot(home: Path, dirs: Iterable[str], config_paths: Iterable[str] = ()) -> Snapshot:
    """Existence of each harness root, its config files and its deployed entries.

    *config_paths* are files watched at any depth (each adapter's user-scope MCP
    config): home-relative, or absolute for one outside the home.
    """
    snapshot: Snapshot = {}
    for relative in config_paths:
        state = _config_state(home, relative)
        if state is not None:
            snapshot[relative] = state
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
        deploy_dirs = deploy_dir_names() | _ROOT_DEPLOY_DIRS.get(relative, frozenset())
        for entry in entries:
            name = f"{relative}/{entry.name}"
            if name in snapshot:
                continue  # an adapter config path, already recorded
            if entry.name in config_files:
                snapshot[name] = _file_state(entry.path)
            elif entry.name in deploy_dirs and entry.is_dir(follow_symlinks=False):
                snapshot[name] = ("dir",)
                _record_tree(snapshot, entry.path, name)
            elif entry.name in deploy_dirs and _linked_dir(entry.path) is not None:
                snapshot[name] = ("link", os.readlink(entry.path))
                _record_tree(snapshot, entry.path, name)
            elif entry.name in deploy_dirs:
                # A regular file, a link to a file or a dangling link where a
                # deploy dir would be: recorded, so a write through it shows.
                try:
                    snapshot[name], _ = _entry_state(entry.path, entry.stat(follow_symlinks=False))
                except OSError as exc:
                    snapshot[name] = ("unreadable", exc.errno)
    return snapshot


def changes(before: Mapping[str, tuple], after: Mapping[str, tuple]) -> list[str]:
    """Paths that appeared, disappeared or changed, with how (home-relative as ``~/``)."""
    found = []
    for path in sorted(set(before) | set(after)):
        shown = path if os.path.isabs(path) else f"~/{path}"
        if path not in before:
            found.append(f"{shown} (created)")
        elif path not in after:
            found.append(f"{shown} (removed)")
        elif before[path] != after[path]:
            found.append(f"{shown} (changed)")
    return found


OPT_OUT = "APM_REAL_HOME_GUARD"
# tests/conftest.py drops CI after importing this module; keep the runner's value.
_CI_AT_IMPORT = os.environ.get("CI", "")


def _on_ci() -> bool:
    values = (os.environ.get("GITHUB_ACTIONS", ""), os.environ.get("CI", ""), _CI_AT_IMPORT)
    return any(value.strip().lower() not in ("", "0", "false") for value in values)


def opted_out(config: pytest.Config | None = None) -> bool:
    """``APM_REAL_HOME_GUARD=0`` turns the guard off for a local run; any CI ignores it."""
    if os.environ.get(OPT_OUT) != "0" or _on_ci():
        return False
    if config is not None and not getattr(config, "_apm_real_home_opt_out_said", False):
        config._apm_real_home_opt_out_said = True
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(f"[!] real-home guard disabled by {OPT_OUT}=0 (local run)")
    return True


class RealHomeGuard:
    """pytest plugin: fail the session if it changed *home*'s harness directories."""

    def __init__(
        self,
        home: Path | None,
        dirs: Iterable[str] | None = None,
        config_paths: Iterable[str] | None = None,
        root_env: dict[str, str | None] | None = None,
    ) -> None:
        self.home = home
        self.root_env = root_env
        self.dirs = tuple(dirs) if dirs is not None else None
        self.config_paths = tuple(config_paths) if config_paths is not None else None
        self.before: Snapshot | None = None

    def _active(self, config: pytest.Config) -> bool:
        # A --collect-only session runs no test, so it cannot be the writer; a
        # nested one (the Windows gate's marker collection) would otherwise blame
        # itself for a write a concurrent session made. The session that runs the
        # tests guards the home.
        return (
            self.home is not None
            and not hasattr(config, "workerinput")
            and not config.getoption("collectonly", False)
            and not opted_out(config)
        )

    def _dirs(self) -> tuple[str, ...]:
        if self.dirs is None:
            self.dirs = harness_dirs()
        return self.dirs

    def _config_paths(self) -> tuple[str, ...]:
        if self.config_paths is None:
            self.config_paths = adapter_config_paths(self.root_env)
        return self.config_paths

    def _snapshot(self) -> Snapshot:
        return take_snapshot(self.home, self._dirs(), self._config_paths())

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionstart(self, session: pytest.Session) -> None:
        if self._active(session.config):
            self.before = self._snapshot()

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if self.before is None or not self._active(session.config):
            return
        found = changes(self.before, self._snapshot())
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
