"""``apm audit --ci`` fails when a v4 lock's legacy hash mirror is edited (#6609).

A lockfile with a ``deployments`` ledger also writes each dependency's
``deployed_file_hashes`` as a legacy mirror. Older readers trust that mirror,
so an edit to it alone must fail the audit and name the file and both hashes;
an untouched lock stays green. The audit never writes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-audit.lock_integrity_detects_tamper"),
]

_SKILL = ".claude/skills/mirror-scope/SKILL.md"
_LOCK = "apm.lock.yaml"
_FORGED = "sha256:" + "0" * 64


@dataclass(frozen=True)
class _World:
    project: LocalPackage
    environment: dict[str, str]
    runner: ApmLifecycleRunner


def _world(root: Path, apm_binary_path: Path) -> _World:
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("mirror-source")
    sources.add_skill(
        package,
        "mirror-scope",
        "---\nname: mirror-scope\ndescription: Lock mirror fixture\n---\n# mirror-scope\n",
    )
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    repository = repositories.create("mirror-source", source_tree=package.root)
    commit = repositories.commit(repository, message="seed mirror source")
    remote_url = "https://github.com/apm-fixture-org/mirror-source"
    project = LocalPackageFactory(isolated.work_root).create(
        "mirror-consumer",
        dependencies=({"git": remote_url, "ref": commit.sha, "alias": "mirror-source"},),
        targets=("claude",),
    )
    return _World(
        project=project,
        environment=repositories.url_rewrite_subprocess_env(repository, remote_url),
        runner=ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=90),
    )


def _run(world: _World, *args: str, expected: int, scenario_id: str) -> CommandResult:
    result = world.runner.run(
        args, scenario_id=scenario_id, cwd=world.project.root, env=world.environment
    )
    assert result.returncode == expected, (result.stdout, result.stderr)
    return result


def _installed(tmp_path: Path, apm_binary_path: Path) -> tuple[_World, str]:
    world = _world(tmp_path / "world", apm_binary_path)
    _run(world, "install", "--parallel-downloads", "0", expected=0, scenario_id="install")
    lock = load_yaml(world.project.root / _LOCK)
    assert lock["deployments"], "the installed lock must carry the deployments ledger"
    (dependency,) = lock["dependencies"]
    recorded = dependency["deployed_file_hashes"][_SKILL]
    (row,) = [row for row in lock["deployments"] if row["value"] == _SKILL]
    assert row["content_hash"] == recorded
    return world, recorded


def _snapshot(world: _World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(
        world.project.root,
        targets=("claude",),
        config_paths=(PurePosixPath(_SKILL), PurePosixPath(_LOCK)),
    )


def test_audit_fails_when_only_the_legacy_hash_mirror_is_edited(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, recorded = _installed(tmp_path, apm_binary_path)
    lock_path = world.project.root / _LOCK
    lock = load_yaml(lock_path)
    lock["dependencies"][0]["deployed_file_hashes"][_SKILL] = _FORGED
    dump_yaml(lock, lock_path)
    before = _snapshot(world)

    result = _run(world, "audit", "--ci", expected=1, scenario_id="audit-tampered-mirror")

    assert "[x]      | lockfile-mirror-consistent | lockfile mirror disagrees" in result.stdout
    detail = f"- {_SKILL}: apm-fixture-org/mirror-source deployed_file_hashes has {_FORGED}, deployments has {recorded}"
    assert detail in result.stderr, result.stderr
    assert "Run 'apm install' to rewrite the lockfile mirror." in result.stderr
    assert _snapshot(world) == before

    _run(world, "install", "--parallel-downloads", "0", expected=0, scenario_id="install-hint")
    assert load_yaml(lock_path)["dependencies"][0]["deployed_file_hashes"][_SKILL] == recorded
    _run(world, "audit", "--ci", expected=0, scenario_id="audit-after-hint")


def test_audit_passes_a_lock_whose_mirror_matches_its_deployments(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, _recorded = _installed(tmp_path, apm_binary_path)
    before = _snapshot(world)

    result = _run(world, "audit", "--ci", expected=0, scenario_id="audit-consistent-mirror")

    assert "lockfile mirror disagrees" not in result.stdout + result.stderr
    assert _snapshot(world) == before
