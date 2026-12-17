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
    apm_home: Path
    remote: str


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
        apm_home=isolated.config_root,
        remote=f"apm-fixture-org/mirror-source#{commit.sha}",
    )


def _run(
    world: _World,
    *args: str,
    expected: int,
    scenario_id: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> CommandResult:
    result = world.runner.run(
        args,
        scenario_id=scenario_id,
        cwd=cwd or world.project.root,
        env={**world.environment, **(env or {})},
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


@pytest.mark.parametrize(
    ("ci", "remedy"),
    [
        pytest.param(False, "Run 'apm install' to rewrite the lockfile mirror.", id="local"),
        pytest.param(
            True,
            "Run 'apm install --no-frozen' to rewrite the lockfile mirror, then commit "
            "apm.lock.yaml.",
            id="ci-frozen-safe",
        ),
    ],
)
def test_audit_fails_when_only_the_legacy_hash_mirror_is_edited(
    tmp_path: Path, apm_binary_path: Path, ci: bool, remedy: str
) -> None:
    """A project-scope audit names the project install; under CI the frozen-safe one,
    never a --global remedy (#6635 review: the user-scope variant leaves this alone)."""
    world, recorded = _installed(tmp_path, apm_binary_path)
    env = {"CI": "true"} if ci else {"CI": ""}
    lock_path = world.project.root / _LOCK
    lock = load_yaml(lock_path)
    lock["dependencies"][0]["deployed_file_hashes"][_SKILL] = _FORGED
    dump_yaml(lock, lock_path)
    before = _snapshot(world)

    result = _run(world, "audit", "--ci", expected=1, scenario_id="audit-tampered-mirror", env=env)

    assert "[x]      | lockfile-mirror-consistent | lockfile mirror disagrees" in result.stdout
    detail = f"- {_SKILL}: apm-fixture-org/mirror-source deployed_file_hashes has {_FORGED}, deployments has {recorded}"
    assert detail in result.stderr, result.stderr
    said = " ".join(result.stderr.split())
    assert remedy in said and "--global" not in said, result.stderr
    assert _snapshot(world) == before

    hint = ("install", "--no-frozen") if ci else ("install",)
    _run(world, *hint, "--parallel-downloads", "0", expected=0, scenario_id="install-hint", env=env)
    assert load_yaml(lock_path)["dependencies"][0]["deployed_file_hashes"][_SKILL] == recorded
    _run(world, "audit", "--ci", expected=0, scenario_id="audit-after-hint", env=env)


def test_audit_passes_a_lock_whose_mirror_matches_its_deployments(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, _recorded = _installed(tmp_path, apm_binary_path)
    before = _snapshot(world)

    result = _run(world, "audit", "--ci", expected=0, scenario_id="audit-consistent-mirror")

    assert "lockfile mirror disagrees" not in result.stdout + result.stderr
    assert _snapshot(world) == before


@pytest.mark.parametrize(
    ("ci", "remedy", "hint"),
    [
        pytest.param(
            False,
            "Run 'apm install --global' to rewrite the lockfile mirror.",
            ("install", "--global"),
            id="local",
        ),
        pytest.param(
            True,
            "Run 'apm install --global --no-frozen' to rewrite the lockfile mirror.",
            ("install", "--global", "--no-frozen"),
            id="ci",
        ),
    ],
)
def test_a_user_scope_audit_names_the_global_install_and_it_rewrites_the_user_mirror(
    tmp_path: Path, apm_binary_path: Path, ci: bool, remedy: str, hint: tuple[str, ...]
) -> None:
    """#6635 review: an audit run in APM_HOME judges the user installation, so its remedy
    is the user install (``--global``), never a project install against APM_HOME; the
    printed command, run as printed, rewrites the user lock's mirror and the audit passes."""
    world = _world(tmp_path / "world", apm_binary_path)
    env = {"CI": "true"} if ci else {"CI": ""}
    elsewhere = world.project.root.parent
    # The user manifest declares the fixture, as a project's does: the install resolves
    # it through the local git rewrite, never a hosted lookup CI has no credential for.
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_bytes((world.project.root / "apm.yml").read_bytes())
    _run(
        world,
        "install",
        "--global",
        "--parallel-downloads",
        "0",
        expected=0,
        scenario_id="install-global",
        cwd=elsewhere,
    )
    lock_path = world.apm_home / _LOCK
    lock = load_yaml(lock_path)
    (dependency,) = lock["dependencies"]
    (path, recorded), *_ = dependency["deployed_file_hashes"].items()
    dependency["deployed_file_hashes"][path] = _FORGED
    dump_yaml(lock, lock_path)

    result = _run(
        world, "audit", "--ci", expected=1, scenario_id="audit-user", cwd=world.apm_home, env=env
    )

    said = " ".join(result.stderr.split())
    assert "lockfile mirror disagrees" in result.stdout, (result.stdout, result.stderr)
    assert remedy in said and "commit apm.lock.yaml" not in said, result.stderr

    _run(world, *hint, expected=0, scenario_id="install-global-hint", cwd=elsewhere, env=env)
    assert load_yaml(lock_path)["dependencies"][0]["deployed_file_hashes"][path] == recorded
    _run(
        world,
        "audit",
        "--ci",
        expected=0,
        scenario_id="audit-user-after",
        cwd=world.apm_home,
        env=env,
    )
