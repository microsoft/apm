"""A non-regular apm.lock.yaml is refused by name, never waited on (#5619, #5666).

PROMISE: P-LAW-filesystem.regular_files_only -- APM never blocks on, reads
through or writes a non-regular lockfile; it refuses within bounded time.
PROMISE: P-OWN-read-only-lockfile-path -- every disk read of a lockfile goes
through one reader that never blocks: a FIFO, socket or device at
apm.lock.yaml is refused (source: src/apm_cli/deps/lockfile_regular.py).
PROMISE: P-LAW-outcome.status_matches_state -- the refusal names the path and
exits 1; P-LAW-transaction.failed_command_preserves_state -- apm.yml, the
lockfile path (still a FIFO) and every deployed file are left as they were.

A FIFO blocks a reader until some writer opens it, so before this fix every
cell below hung until the runner's bounded timeout. Commands run through the
CLI driver with that short timeout, not the scenario kit: the kit parses the
lockfile itself, which would hang the test at the parent.

Every lockfile reader goes through that owner (#5666): the read-only and
maintenance commands (prune, audit, deps list, outdated) refuse too, within
10 seconds, naming the path once with the remedy.

An ``apm install <package>`` reads the lockfile's identity for its manifest
journal (manifest_journal._lock_identity) before the pipeline: that read never
blocks either. ``apm view`` re-raises the refusal instead of reading the
lockfile as absent, so it also exits 1 (#5678 upgrade note).

CELL: OP={install,install <package>,update,uninstall,install <bundle>,prune,audit,
         deps list,outdated,view}
      SRC={local-path,local-bundle} PRIM=skill SCOPE={project,user} LOCK=fifo
"""

from __future__ import annotations

import os
import socket
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.platform_sensitive,
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-OWN-read-only-lockfile-path",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_TIMEOUT = 45.0
# The record's bound for a refusal (#5666): a FIFO is judged, never waited on.
_REFUSAL_TIMEOUT = 10.0
_SAYS = "apm.lock.yaml is not a regular file"
_REMEDY = "Remove it or replace it with a regular lockfile"
# Files a command may touch before its entry gate (version check, receipts).
_BOOKKEEPING = ("last_version_check", ".apm-lifecycle.lock", "device-id")
# Deployment receipts are durable state: a refused command must not write them.
_BOOKKEEPING_DIRS = (".cache", ".local")

_needs_fifo = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "mkfifo"),
    reason="FIFOs are POSIX-only (os.mkfifo)",
)


def _state(roots: dict[str, Path]) -> dict[str, tuple]:
    """Every entry under *roots*: kind, and the bytes of a regular file. Never opens a FIFO."""
    state: dict[str, tuple] = {}
    for label, root in roots.items():
        for directory, dirs, files in os.walk(root):
            dirs[:] = [name for name in dirs if name not in _BOOKKEEPING_DIRS]
            for name in dirs:
                # A refused command creates no directory either (RT: install -g
                # must not create ~/.apm/apm_modules before its gate refuses).
                path = Path(directory, name)
                state[f"{label}:{path.relative_to(root).as_posix()}"] = (
                    "dir",
                    stat.S_IFMT(path.lstat().st_mode),
                )
            for name in files:
                if name in _BOOKKEEPING:
                    continue
                path = Path(directory, name)
                mode = path.lstat().st_mode
                key = f"{label}:{path.relative_to(root).as_posix()}"
                if stat.S_ISREG(mode) and os.access(path, os.R_OK):
                    state[key] = ("file", path.read_bytes())
                elif stat.S_ISREG(mode):
                    state[key] = ("unreadable", stat.S_IMODE(mode), path.lstat().st_size)
                else:
                    state[key] = ("special", stat.S_IFMT(mode))
    return state


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"


def _run_bounded(world, argv: str, scope: str, timeout: float = _TIMEOUT) -> CommandResult:
    """Run *argv* once; a hang raises the runner's timeout (the pre-fix failure)."""
    args = driver.command_args(argv, scope=scope)
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=timeout)
    return runner.run(
        args,
        cwd=driver.command_cwd(world, scope),
        env=world.env,
        scenario_id=f"lockfile-fifo-{args[0]}",
    )


def _manifest_root(world, scope: str) -> Path:
    return world.apm_home if scope == "user" else world.project


_CELLS = [
    ("install", "project"),
    ("install", "user"),
    # The manifest journal reads the lockfile identity at install entry (_lock_identity).
    ("install-package", "project"),
    ("install-package", "user"),
    ("update", "project"),
    ("update", "user"),
    ("uninstall", "project"),
    ("uninstall", "user"),
    ("bundle-install", "project"),
    ("bundle-install", "user"),
    ("prune", "project"),
    ("audit", "project"),
    ("deps-list", "project"),
    ("deps-list", "user"),
    ("outdated", "project"),
    ("outdated", "user"),
    ("view", "project"),
]


@_needs_fifo
@pytest.mark.parametrize(("op", "scope"), _CELLS, ids=[f"{op}-{scope}" for op, scope in _CELLS])
def test_a_fifo_lockfile_is_refused_without_hanging(lifecycle_world, op, scope) -> None:
    world = lifecycle_world
    skill = world.packages["p-skill"].spec
    installed = driver.run(world, f"install {skill}", scope=scope)
    assert installed.returncode == 0, _evidence(installed)
    lock = _manifest_root(world, scope) / "apm.lock.yaml"
    lock.unlink()
    os.mkfifo(lock)
    roots = {"project": world.project, "home": world.home, "apm-home": world.apm_home}
    before = _state(roots)

    line = {
        "install": "install",
        "install-package": f"install {world.packages['p-child'].spec}",
        "update": "update",
        "uninstall": f"uninstall {skill}",
        "bundle-install": f"install {world.packages['p-pack:bundle'].spec}",
        "prune": "prune",
        "audit": "audit",
        "deps-list": "deps list",
        "outdated": "outdated",
        "view": "view p-skill",
    }[op]
    result = _run_bounded(world, line, scope, timeout=_REFUSAL_TIMEOUT)
    output = result.stdout + result.stderr

    assert result.returncode == 1, _evidence(result)
    assert output.count(_SAYS) == 1, _evidence(result)
    assert output.count(lock.name) == 1, _evidence(result)  # the path, named once
    assert output.count(_REMEDY) == 1, _evidence(result)
    assert stat.S_ISFIFO(lock.lstat().st_mode), "the lockfile path was replaced"
    assert _state(roots) == before, "a refused command changed durable state"


@_needs_fifo
def test_a_regular_lockfile_still_installs(lifecycle_world) -> None:
    """Control: the same flow with a regular lockfile converges (exit 0)."""
    world = lifecycle_world
    skill = world.packages["p-skill"].spec
    installed = driver.run(world, f"install {skill}")
    assert installed.returncode == 0, _evidence(installed)
    lock = world.project / "apm.lock.yaml"
    assert stat.S_ISREG(lock.lstat().st_mode)

    again = _run_bounded(world, "install", "project")

    assert again.returncode == 0, _evidence(again)
    assert _SAYS not in again.stdout + again.stderr


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX mode bits do not bind root, and Windows has no chmod 000",
)
def test_an_unreadable_lockfile_fails_a_non_frozen_install_closed(lifecycle_world) -> None:
    """chmod 000 on apm.lock.yaml with CI unset (a non-frozen install): exit 1, the lock
    named, nothing changed -- never treated as an absent lockfile (QL #5622)."""
    world = lifecycle_world
    skill = world.packages["p-skill"].spec
    installed = driver.run(world, f"install {skill}")
    assert installed.returncode == 0, _evidence(installed)
    lock = world.project / "apm.lock.yaml"
    roots = {"project": world.project, "home": world.home, "apm-home": world.apm_home}
    lock.chmod(0)
    try:
        before = _state(roots)
        world.env.pop("CI", None)  # CI would make the install frozen (req-lk-018)
        result = _run_bounded(world, "install", "project")

        assert result.returncode == 1, _evidence(result)
        assert "apm.lock.yaml" in result.stdout + result.stderr, _evidence(result)
        assert _state(roots) == before, "a refused install changed durable state"
    finally:
        lock.chmod(0o644)


# -- #5666 second engineer: every non-regular kind, named once, refused once ----
# CELL: OP={install,deps list,deps tree,prune,audit --ci} LOCK={socket,directory}
#       SCOPE={project,user(deps list)}; plus the printed remedy executed.
_KIND = {"socket": "(it is a socket)", "directory": "(it is a directory)"}
# How each command renders the refusal (the prefix is printed once with it).
_RENDERED = {
    "deps list": "Error listing dependencies:",
    "deps tree": "Error showing dependency tree:",
}


def _make_socket(path: Path) -> None:
    """Leave a UNIX socket file at *path*, bound under a short path (AF_UNIX length cap)."""

    scratch = Path(tempfile.mkdtemp(prefix="apm-sock-", dir="/tmp"))
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.bind(str(scratch / "s"))
        os.rename(scratch / "s", path)
    finally:
        scratch.rmdir()


def _replace_lock(lock: Path, kind: str) -> None:
    lock.unlink()
    if kind == "socket":
        _make_socket(lock)
    else:
        lock.mkdir()


def _is_kind(lock: Path, kind: str) -> bool:
    mode = lock.lstat().st_mode
    return stat.S_ISSOCK(mode) if kind == "socket" else stat.S_ISDIR(mode)


_needs_posix_socket = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(socket, "AF_UNIX"),
    reason="UNIX sockets and FIFOs are POSIX-only",
)

_KIND_CELLS = [
    ("install", "project", "socket"),
    ("install", "project", "directory"),
    # Upgrade note (#5678): v0.39.2 `deps list`/`deps tree` exited 0 on a directory
    # lockfile and silently listed apm_modules; they now exit 1.
    ("deps list", "project", "directory"),
    ("deps list", "user", "socket"),
    ("deps tree", "project", "directory"),
    ("deps tree", "project", "socket"),
    ("prune", "project", "socket"),
    ("audit --ci", "project", "socket"),
    ("audit --ci", "project", "directory"),
    # Upgrade note (#5678): v0.39.2 `apm view` read such a lockfile as absent and exited 0.
    ("view p-skill", "project", "directory"),
    ("view p-skill", "project", "socket"),
]


@_needs_posix_socket
@pytest.mark.parametrize(
    ("op", "scope", "kind"),
    _KIND_CELLS,
    ids=[f"{op.replace(' ', '-')}-{scope}-{kind}" for op, scope, kind in _KIND_CELLS],
)
def test_every_non_regular_kind_is_refused_by_name(lifecycle_world, op, scope, kind) -> None:
    """A socket or directory at apm.lock.yaml: exit 1 within 10 s, the kind and the
    remedy named once, nothing swallowed, the tree and the special file unchanged."""
    world = lifecycle_world
    skill = world.packages["p-skill"].spec
    installed = driver.run(world, f"install {skill}", scope=scope)
    assert installed.returncode == 0, _evidence(installed)
    lock = _manifest_root(world, scope) / "apm.lock.yaml"
    _replace_lock(lock, kind)
    roots = {"project": world.project, "home": world.home, "apm-home": world.apm_home}
    before = _state(roots)

    result = _run_bounded(world, op, scope, timeout=_REFUSAL_TIMEOUT)
    output = result.stdout + result.stderr

    assert result.returncode == 1, _evidence(result)
    assert output.count(_SAYS) == 1, _evidence(result)
    assert output.count(_KIND[kind]) == 1, _evidence(result)
    assert output.count(_REMEDY) == 1, _evidence(result)
    prefix = _RENDERED.get(op)
    if prefix is not None:
        # Not swallowed: the subcommand reports the refusal itself, once.
        assert output.count(prefix) == 1, _evidence(result)
    assert _is_kind(lock, kind), "the special lockfile was replaced"
    assert _state(roots) == before, "a refused command changed durable state"


@_needs_posix_socket
def test_the_printed_remedy_lets_the_same_command_succeed(lifecycle_world) -> None:
    """Follow the remedy the refusal prints (remove the socket), rerun: exit 0, a regular lock."""
    world = lifecycle_world
    skill = world.packages["p-skill"].spec
    installed = driver.run(world, f"install {skill}")
    assert installed.returncode == 0, _evidence(installed)
    lock = world.project / "apm.lock.yaml"
    _replace_lock(lock, "socket")

    refused = _run_bounded(world, "install", "project", timeout=_REFUSAL_TIMEOUT)
    assert refused.returncode == 1, _evidence(refused)
    assert (refused.stdout + refused.stderr).count(_REMEDY) == 1, _evidence(refused)

    lock.unlink()  # "Remove it ... then retry your original command."
    retried = _run_bounded(world, "install", "project")

    assert retried.returncode == 0, _evidence(retried)
    assert _SAYS not in retried.stdout + retried.stderr
    assert stat.S_ISREG(lock.lstat().st_mode)
    assert "dependencies:" in lock.read_text(encoding="utf-8")


@_needs_fifo
def test_view_of_an_installed_package_reads_a_regular_lockfile(lifecycle_world) -> None:
    """Control for the view cells: with a regular lockfile `apm view p-skill` succeeds,
    so their exit 1 comes from the refused lockfile, not from an unresolved package."""
    world = lifecycle_world
    installed = driver.run(world, f"install {world.packages['p-skill'].spec}", scope="project")
    assert installed.returncode == 0, _evidence(installed)

    result = _run_bounded(world, "view p-skill", "project", timeout=_REFUSAL_TIMEOUT)

    assert result.returncode == 0, _evidence(result)
    assert "p-skill" in result.stdout, _evidence(result)


@_needs_fifo
def test_a_bundle_whose_own_lockfile_is_a_fifo_is_refused(lifecycle_world) -> None:
    """A local bundle directory whose apm.lock.yaml is a FIFO is refused by name, never
    read as a bundle without a lockfile (#5678 review: local_bundle is_file pre-check)."""
    import shutil

    world = lifecycle_world
    bundle = world.root / "unpacked-bundle"
    shutil.unpack_archive(world.packages["p-pack:bundle"].spec, bundle)
    (lock,) = bundle.rglob("apm.lock.yaml")
    lock.unlink()
    os.mkfifo(lock)
    roots = {"project": world.project, "home": world.home, "apm-home": world.apm_home}
    before = _state(roots)

    result = _run_bounded(world, f"install {lock.parent}", "project", timeout=_REFUSAL_TIMEOUT)
    output = result.stdout + result.stderr

    assert result.returncode == 1, _evidence(result)
    assert output.count(_SAYS) == 1, _evidence(result)
    assert output.count("(it is a FIFO)") == 1, _evidence(result)
    assert stat.S_ISFIFO(lock.lstat().st_mode), "the bundle lockfile was replaced"
    assert _state(roots) == before, "a refused command changed durable state"
