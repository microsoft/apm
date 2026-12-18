"""A deny names a subpath package by its repository coordinate too (req-pl-018 (a)).

A package declared at a virtual path of a repository is denied by a ``deny`` entry
naming that repository on every path that judges the graph: install (direct and
transitive), ``install --frozen`` and ``audit --ci``. ``allow`` stays exact on the
full package path. Git fetches go to local origins through ``insteadOf``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.policy_refusal_parity"),
]

HOST = "git.corp.test"
_SKILLS = f"https://{HOST}/org/skills.git"
_KIT = f"https://{HOST}/team/kit.git"
_SUBPATH = {"git": _SKILLS, "path": "skills/lint", "ref": "v1.0.0"}


def _skill(root: Path, name: str) -> None:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name.rsplit('/', 1)[-1]}\ndescription: d\n---\nbody\n", "ascii")


def _world(tmp_path: Path, *, transitive: bool) -> tuple[dict, Path]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    skills = repositories.create("skills")
    _skill(skills.worktree, "skills/lint")
    repositories.tag(skills, "v1.0.0", repositories.commit(skills, message="v1"))
    pairs = [(skills, _SKILLS)]
    declared = _SUBPATH
    if transitive:
        kit = repositories.create("kit")
        _skill(kit.worktree, ".apm/skills/kit")
        dump_yaml(
            {"name": "kit", "version": "1.0.0", "dependencies": {"apm": [_SUBPATH]}},
            kit.worktree / "apm.yml",
        )
        repositories.tag(kit, "v1.0.0", repositories.commit(kit, message="v1"))
        pairs.append((kit, _KIT))
        declared = {"git": _KIT, "ref": "v1.0.0"}
    env = repositories.url_rewrite_subprocess_env_many(pairs)
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9",
        https_proxy="http://127.0.0.1:9",
        APM_PROGRESS="never",
        APM_DISABLE_UPDATE_CHECK="1",
        APM_E2E_TESTS="1",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [declared]},
        },
        project / "apm.yml",
    )
    return env, project


def _policy(tmp_path: Path, rule: dict) -> Path:
    path = tmp_path / "policy.yml"
    dump_yaml({"name": "p", "version": "1", "enforcement": "block", "dependencies": rule}, path)
    return path


def _apm(apm: Path, project: Path, env: dict, *args: str):
    return ApmLifecycleRunner((str(apm),)).run(
        args, scenario_id="-".join(args), cwd=project, env=env
    )


@pytest.mark.parametrize("transitive", [False, True], ids=["direct", "transitive"])
def test_a_repository_deny_refuses_a_package_at_its_subpath(
    tmp_path: Path, apm_binary_path: Path, transitive: bool
) -> None:
    env, project = _world(tmp_path, transitive=transitive)
    policy = _policy(tmp_path, {"deny": ["org/skills"]})

    result = _apm(apm_binary_path, project, env, "install", "--policy", str(policy))

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "denied by pattern: org/skills" in output, output
    assert not (project / "apm.lock.yaml").exists(), output
    assert not (project / ".claude" / "skills" / "lint").exists(), output


def test_frozen_install_and_audit_ci_refuse_a_locked_package_at_a_denied_repository(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    env, project = _world(tmp_path, transitive=False)
    installed = _apm(apm_binary_path, project, env, "install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock = (project / "apm.lock.yaml").read_bytes()
    policy = _policy(tmp_path, {"deny": ["org/skills"]})

    frozen = _apm(apm_binary_path, project, env, "install", "--frozen", "--policy", str(policy))
    audit = _apm(apm_binary_path, project, env, "audit", "--ci", "--policy", str(policy))

    frozen_output = frozen.stdout + frozen.stderr
    audit_output = audit.stdout + audit.stderr
    assert frozen.returncode == 1, frozen_output
    assert "denied by pattern: org/skills" in frozen_output, frozen_output
    assert audit.returncode == 1, audit_output
    assert "org/skills" in audit_output and "dependency-denylist" in audit_output, audit_output
    assert (project / "apm.lock.yaml").read_bytes() == lock


def test_a_repository_allow_does_not_grant_a_package_at_its_subpath(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """req-pl-018 (a): allow matches the full package path; ``org/skills/**`` grants it."""
    env, project = _world(tmp_path, transitive=False)
    policy = _policy(tmp_path, {"allow": ["org/skills"]})

    result = _apm(apm_binary_path, project, env, "install", "--policy", str(policy))

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "not in allowed sources" in output, output
    assert not (project / "apm.lock.yaml").exists(), output
