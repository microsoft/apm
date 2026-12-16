"""A no-op install leaves apm.lock.yaml untouched: same bytes, same inode.

A converged project adds a second local package, then runs a bare ``apm install``
twice. Both packages ship the same skills byte for byte, so the recorded owner of
every shared path must stay the first declared package (the precedence winner,
#6693) after every step, never the package a named or bare install integrated last.
The last bare install changes nothing, so the lock writer must not publish the
lockfile again: an atomic replace would keep the bytes but give the file a new
inode and mtime. The world mirrors the perf harness's journal journeys.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.fixtures.perf.offline import isolated_environment
from tests.utils.apm_launcher import guarded_env, is_engine_command

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-LAW-idempotency.byte_stable")]


def _skills_package(root: Path, skills: int = 3) -> Path:
    """A local package; every one this module builds ships the same skills."""
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: skills\nversion: 1.0.0\n", encoding="utf-8")
    for i in range(skills):
        skill = root / ".apm" / "skills" / f"s{i:02d}"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: s{i:02d}\ndescription: skill {i}\n---\nBody {i}.\n", encoding="utf-8"
        )
    return root


def _install(apm: list[str], project: Path, env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*apm, "install", *args],
        cwd=project,
        env=guarded_env(env) if is_engine_command(apm) else env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _recorded_owners(lock: Path) -> dict[str, tuple[tuple[str, ...], tuple[str, ...], str]]:
    """Per deployed path: (packages listing it, deployment owners, active owner)."""
    data = load_yaml(lock)
    listed: dict[str, list[str]] = {}
    for dep in data.get("dependencies") or ():
        for rel in dep.get("deployed_files") or ():
            listed.setdefault(rel, []).append(dep["local_path"])
    return {
        row["value"]: (
            tuple(listed.get(row["value"], ())),
            tuple(row.get("owners") or ()),
            row.get("active_owner"),
        )
        for row in data.get("deployments") or ()
    }


def _lock_identity(lock: Path) -> tuple[bytes, int, int]:
    stat = lock.stat()
    return lock.read_bytes(), stat.st_ino, stat.st_mtime_ns


@pytest.mark.skipif(os.name != "posix", reason="inode identity is a POSIX observation")
def test_a_noop_install_never_republishes_the_lockfile(tmp_path: Path, apm_binary_path) -> None:
    apm = [str(apm_binary_path)]
    isolated, env = isolated_environment(tmp_path / "env")
    env = {**env, "APM_GITHUB_AUTH_FIRST": "0"}
    installed = _skills_package(isolated.package_root / "first-package")
    added = _skills_package(isolated.package_root / "added-package")
    project = isolated.work_root / "journaled"
    (project / ".claude").mkdir(parents=True)
    manifest = {
        "name": "journaled-project",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [str(installed)]},
    }
    dump_yaml(manifest, project / "apm.yml")
    lock = project / "apm.lock.yaml"
    winner = str(installed)
    shared = {f".claude/skills/s{i:02d}{leaf}" for i in range(3) for leaf in ("", "/SKILL.md")}
    # The add, then a bare install that settles; both keep the first declared owner.
    for args in ((), (str(added),), ()):
        result = _install(apm, project, env, *args)
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        owners = _recorded_owners(lock)
        assert set(owners) == shared, owners
        assert all(owner == ((winner,), (winner,), winner) for owner in owners.values()), (
            args,
            owners,
        )
    before = _lock_identity(lock)

    noop = _install(apm, project, env)

    assert noop.returncode == 0, noop.stdout[-2000:] + noop.stderr[-2000:]
    after = _lock_identity(lock)
    assert after[0] == before[0], "a no-op install rewrote apm.lock.yaml's bytes"
    assert after[1:] == before[1:], (
        "a no-op install re-published apm.lock.yaml (new inode or mtime)"
    )
    assert not list(project.glob("apm-atomic-*")), "a lock publish left its temp file"
    assert _recorded_owners(lock) == owners
