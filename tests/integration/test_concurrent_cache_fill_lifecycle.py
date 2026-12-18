"""Installed-CLI contract: concurrent installs filling one APM cache entry (#5838).

Two real ``apm install`` processes, each in its own project and its own HOME
(two accounts, or a CI runner and a user, that share one ``APM_CACHE_DIR``),
resolve the same git dependency against that cache root. Installs under one
HOME never overlap: the deployment-root lock serializes them. The overlap is
controlled, not
timed: a preload holds the first process inside its fill of the checkout
entry (lock held, staged copy not landed yet) and lets it go only after the
second process has tried that entry's lock once without waiting and recorded
whether the lock was held. The cache owner (``cache/locking.py``: per-shard
file lock, staged directory landed with ``os.replace``) must make the second
process find the entry locked, and both installs must then succeed, deploy
the locked commit's bytes, leave no staging entry and rerun byte-identically.
"""

from __future__ import annotations

import os
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_launcher import guarded_env
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-LAW-source.ref_cache_coherent")]

_RULE = '---\napplyTo: "**"\n---\n# shared rule\n'
_DEPENDENCY = "acme/shared"
_BOUND = 120.0  # seconds; a safety bound on a broken run, never a schedule
# What makes the second process another account's install: its own HOME and state.
_PER_HOME = (
    "HOME",
    "USERPROFILE",
    "APM_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "GH_CONFIG_DIR",
    "AZURE_CONFIG_DIR",
    "LOCALAPPDATA",
    "TMPDIR",
    "TEMP",
    "TMP",
    "APM_TEMP_DIR",
)

# Loaded in each child after the entry guard (which chains to it). The role
# comes from the environment: "hold" pauses before landing a checkout entry
# until the test writes "release"; "probe" tries each shard lock once without
# waiting and records "contended" or "free" before taking it as usual.
_PRELOAD = textwrap.dedent(
    """
    import importlib.abc
    import importlib.machinery
    import os
    import sys
    import time

    _ROLE = os.environ.get("APM_TEST_FILL_ROLE", "")
    _DIR = os.environ.get("APM_TEST_FILL_DIR", "")


    def _note(name):
        with open(os.path.join(_DIR, name), "a", encoding="ascii") as handle:
            handle.write(str(os.getpid()) + "\\n")


    def _patch(module):
        real_lock, real_land = module.shard_lock, module.atomic_land

        def shard_lock(shard_dir, *args, **kwargs):
            lock = real_lock(shard_dir, *args, **kwargs)
            if _ROLE != "probe" or "checkouts" not in str(shard_dir):
                return lock
            real_acquire = lock.acquire
            from filelock import Timeout

            def acquire(*a, **k):
                try:
                    proxy = real_acquire(timeout=0)
                except Timeout:
                    _note("contended")
                    return real_acquire(*a, **k)
                _note("free")
                return proxy

            lock.acquire = acquire
            return lock

        def atomic_land(staged, final, lock):
            if _ROLE == "hold" and "checkouts" in str(final):
                _note("held")
                deadline = time.monotonic() + 120
                while not os.path.exists(os.path.join(_DIR, "release")):
                    if time.monotonic() > deadline:
                        break
                    time.sleep(0.02)
            return real_land(staged, final, lock)

        module.shard_lock, module.atomic_land = shard_lock, atomic_land


    class _Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name != "apm_cli.cache.locking":
                return None
            spec = importlib.machinery.PathFinder.find_spec(name, path)
            if spec is None or spec.loader is None:
                return spec
            real_exec = spec.loader.exec_module

            def exec_module(module):
                real_exec(module)
                _patch(module)

            spec.loader.exec_module = exec_module
            return spec


    if _ROLE and _DIR:
        sys.meta_path.insert(0, _Finder())
    """
)


def _source(root: Path) -> Path:
    rules = root / ".apm" / "instructions"
    rules.mkdir(parents=True)
    (root / "apm.yml").write_text("name: shared\nversion: 1.0.0\n", encoding="ascii")
    (rules / "shared.instructions.md").write_text(_RULE, encoding="ascii")
    return root


def _project(root: Path) -> Path:
    root.mkdir(parents=True)
    dump_yaml(
        {
            "name": root.name,
            "version": "0.1.0",
            "target": "copilot",
            "dependencies": {"apm": [_DEPENDENCY]},
        },
        root / "apm.yml",
    )
    return root


def _locked_commits(project: Path) -> set[str]:
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None
    return {str(dep.resolved_commit) for dep in lock.dependencies.values()}


def _staging_entries(cache_root: Path) -> list[str]:
    """Staging directories a fill left behind (``<entry>.inc.<hex>``, legacy ``.incomplete.``)."""
    return sorted(
        path.name
        for path in cache_root.rglob("*")
        if ".inc." in path.name or ".incomplete." in path.name
    )


def _await(condition, what: str) -> None:
    deadline = time.monotonic() + _BOUND
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


def _start(argv: tuple[str, ...], project: Path, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        argv,
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_a_second_install_waits_for_the_fill_in_flight_and_both_finish_intact(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=environment)
    repository = repositories.create("shared", source_tree=_source(tmp_path / "source"))
    commit = repositories.commit(repository, message="shared v1")
    cache_root = isolated.work_root / "apm-cache"
    signals = tmp_path / "signals"
    signals.mkdir()
    preload = tmp_path / "preload"
    preload.mkdir()
    (preload / "sitecustomize.py").write_text(_PRELOAD, encoding="ascii")
    base = repositories.url_rewrite_subprocess_env(repository, "https://github.com/acme/shared.git")
    path_entries = [str(preload), *filter(None, [base.get("PYTHONPATH", "")])]
    base = {
        **base,
        "APM_CACHE_DIR": str(cache_root),
        "APM_TEST_FILL_DIR": str(signals),
        "PYTHONPATH": os.pathsep.join(path_entries),
    }
    other_home = IsolatedApmEnvironment.create(
        tmp_path / "other-home", base_env=dict(os.environ)
    ).subprocess_env()
    own = {name: other_home[name] for name in _PER_HOME if name in other_home}
    holder_env = guarded_env({**base, "APM_TEST_FILL_ROLE": "hold"})
    prober_env = guarded_env({**base, **own, "APM_TEST_FILL_ROLE": "probe"})
    first, second = _project(isolated.work_root / "first"), _project(isolated.work_root / "second")
    argv = (*apm_engine_command, "install", "--no-policy", "--https")

    holder = _start(argv, first, holder_env)
    prober = None
    try:
        _await(
            lambda: (signals / "held").exists() or holder.poll() is not None,
            "the first install to hold its fill",
        )
        assert (signals / "held").exists(), "the first install never reached its fill"
        prober = _start(argv, second, prober_env)
        _await(
            lambda: (
                (signals / "contended").exists()
                or (signals / "free").exists()
                or prober.poll() is not None
            ),
            "the second install to reach the entry's lock",
        )
        contended = (signals / "contended").exists()
        free = (signals / "free").exists()
        (signals / "release").write_text("go\n", encoding="ascii")
        outputs = [process.communicate(timeout=_BOUND) for process in (holder, prober)]
    finally:
        (signals / "release").touch()
        for process in (holder, prober):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()

    assert contended and not free, (
        "the second install reached the cache entry while the first install's fill was "
        "in flight without finding it locked"
    )
    for project, process, (stdout, stderr) in zip(
        (first, second), (holder, prober), outputs, strict=True
    ):
        assert process.returncode == 0, f"{project.name}\n{stdout}{stderr}"
        deployed = project / ".github" / "instructions" / "shared.instructions.md"
        assert deployed.read_bytes() == _RULE.encode("ascii"), project.name
        assert _locked_commits(project) == {commit.sha}, project.name
        assert "Traceback" not in stdout + stderr
        assert (stdout + stderr).isascii()
    assert _staging_entries(cache_root) == []

    for project, env in ((first, holder_env), (second, prober_env)):
        env = {**env, "APM_TEST_FILL_ROLE": ""}
        lock_bytes = (project / "apm.lock.yaml").read_bytes()
        rerun = subprocess.run(
            argv, cwd=project, env=env, capture_output=True, text=True, timeout=_BOUND
        )
        assert rerun.returncode == 0, rerun.stdout + rerun.stderr
        assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
