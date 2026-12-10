"""Lockfile identity case does not depend on GITHUB_HOST (#5965 claim 2 spike).

A dependency on a GitHub Enterprise Server host is declared with a mixed-case
path. Its lock is written under one ``GITHUB_HOST`` state and read under
another: load, ``audit --ci``, ``install --frozen`` and a plain ``install``
must agree, and the lock bytes must not depend on the environment (AUD A5).
The fetch goes to a local origin through git ``insteadOf``; GitHub tokens are
sentinels that must never reach git (AUD A1/A2).
"""

from __future__ import annotations

import base64
import os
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
    pytest.mark.promise("P-OWN-credential-origin-scope"),
]

GHES = "ghes.corp.test"
OTHER = "other.corp.test"
SENTINEL = "ghp_SENTINEL5965identitycase"
SPELLINGS = ("Org/Repo", "org/repo")
_STATES = {"same": GHES, "unset": None, "other": OTHER}


def _world(tmp_path: Path, declared: list[str]):
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    repository = repositories.create("repo")
    skill = repository.worktree / ".apm" / "skills" / "case-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: case-skill\ndescription: d\n---\nbody\n", encoding="ascii")
    dump_yaml({"name": "case-skill", "version": "1.0.0"}, repository.worktree / "apm.yml")
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="v1"))
    env = repositories.url_rewrite_subprocess_env_many(
        [(repository, f"https://{GHES}/{spelling}.git") for spelling in SPELLINGS]
    )
    env.update(
        GITHUB_APM_PAT=SENTINEL,
        GITHUB_TOKEN=SENTINEL,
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
            "dependencies": {
                "apm": [
                    {"git": f"https://{GHES}/{spec}.git", "ref": "v1.0.0"} for spec in declared
                ],
                "mcp": [],
            },
        },
        project / "apm.yml",
    )
    return isolated, env, project


def _run(apm: Path, project: Path, env: dict, host: str | None, *args: str):
    run_env = {k: v for k, v in env.items() if k != "GITHUB_HOST"}
    if host:
        run_env["GITHUB_HOST"] = host
    trace = project.parent / f"trace-{len(list(project.parent.glob('trace-*')))}.log"
    run_env["GIT_TRACE"] = str(trace)
    result = ApmLifecycleRunner((str(apm),)).run(
        args, scenario_id="-".join(args), cwd=project, env=run_env
    )
    traced = trace.read_text(encoding="utf-8", errors="replace") if trace.exists() else ""
    return result, traced


def _leaks(text: str) -> bool:
    encoded = base64.b64encode(f"x-access-token:{SENTINEL}".encode()).decode()
    return SENTINEL in text or encoded in text


@pytest.mark.parametrize("read_state", sorted(_STATES))
@pytest.mark.parametrize("write_state", ["same", "unset"])
def test_lock_identity_survives_any_github_host_state(
    tmp_path: Path, apm_binary_path: Path, write_state: str, read_state: str
) -> None:
    _, env, project = _world(tmp_path, ["Org/Repo"])
    installed, _ = _run(apm_binary_path, project, env, _STATES[write_state], "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock = (project / "apm.lock.yaml").read_bytes()

    for args in (("audit", "--ci"), ("install", "--frozen"), ("install",)):
        result, traced = _run(apm_binary_path, project, env, _STATES[read_state], *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert (project / "apm.lock.yaml").read_bytes() == lock, f"{args} changed the lock"
        if _STATES[read_state] is None:
            # A2: without GITHUB_HOST the GHES host is not GitHub-class: no token.
            assert not _leaks(traced + result.stdout + result.stderr), args


@pytest.mark.parametrize("write_state", ["same", "unset"])
def test_fresh_lock_bytes_do_not_depend_on_github_host(
    tmp_path: Path, apm_binary_path: Path, write_state: str
) -> None:
    """A5: the same manifest writes the same lock under every GITHUB_HOST state."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    _run(apm_binary_path, project, env, _STATES[write_state], "install")
    first = (project / "apm.lock.yaml").read_bytes()
    (project / "apm.lock.yaml").unlink()
    other = "unset" if write_state == "same" else "same"
    result, _ = _run(apm_binary_path, project, env, _STATES[other], "install")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _strip_generated(first) == _strip_generated((project / "apm.lock.yaml").read_bytes())


def _strip_generated(data: bytes) -> bytes:
    return b"\n".join(
        line for line in data.splitlines() if not line.lstrip().startswith(b"generated_at")
    )


MAIN_APM = Path(os.environ.get("SPIKE_MAIN_APM", "/tmp/mainbin/apm"))


def _skill_repo(repositories: LocalGitRepositoryFactory, name: str, deps: list[str] = ()):
    repository = repositories.create(name)
    skill = repository.worktree / ".apm" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(f"---\nname: {name}\ndescription: d\n---\nbody\n", encoding="ascii")
    manifest = {"name": name, "version": "1.0.0"}
    if deps:
        manifest["dependencies"] = {"apm": list(deps)}
    dump_yaml(manifest, repository.worktree / "apm.yml")
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="v1"))
    return repository


def _rows(project: Path, suffix: str) -> list[str]:
    from apm_cli.deps.lockfile import LockFile

    lock = LockFile.read(project / "apm.lock.yaml")
    return sorted(
        d.get_unique_key()
        for d in lock.get_package_dependencies()
        if d.repo_url.lower().endswith(suffix)
    )


@pytest.mark.parametrize("read_state", sorted(_STATES))
def test_upgrade_from_a_lock_main_wrote_under_github_host(
    tmp_path: Path, apm_binary_path: Path, read_state: str
) -> None:
    """D: the legacy folded pair loads; frozen and audit agree; one install converges."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    written, _ = _run(MAIN_APM, project, env, GHES, "install")
    assert written.returncode == 0, written.stdout + written.stderr
    legacy = (project / "apm.lock.yaml").read_bytes()
    assert b"materialization_repo_url: Org/Repo" in legacy
    skill = project / ".claude" / "skills" / "case-skill" / "SKILL.md"
    deployed = skill.read_bytes()
    host = _STATES[read_state]
    for args in (("audit", "--ci"), ("install", "--frozen")):
        result, _ = _run(apm_binary_path, project, env, host, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert (project / "apm.lock.yaml").read_bytes() == legacy, args
    converged, _ = _run(apm_binary_path, project, env, host, "install")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    after = (project / "apm.lock.yaml").read_bytes()
    rerun, _ = _run(apm_binary_path, project, env, host, "install")
    assert rerun.returncode == 0
    assert (project / "apm.lock.yaml").read_bytes() == after, "rerun changed the lock"
    assert skill.read_bytes() == deployed
    assert len(_rows(project, "/repo")) == 1


@pytest.mark.parametrize("read_state", ["same", "unset"])
@pytest.mark.parametrize("write_state", ["same", "unset"])
def test_downgrade_main_reads_the_candidate_lock(
    tmp_path: Path, apm_binary_path: Path, write_state: str, read_state: str
) -> None:
    """E: the current release reads the candidate's lock without a crash or re-key."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    written, _ = _run(apm_binary_path, project, env, _STATES[write_state], "install")
    assert written.returncode == 0
    lock = (project / "apm.lock.yaml").read_bytes()
    for args in (("audit", "--ci"), ("install", "--frozen")):
        result, _ = _run(MAIN_APM, project, env, _STATES[read_state], *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert (project / "apm.lock.yaml").read_bytes() == lock, args


@pytest.mark.parametrize("root_first", [True, False], ids=["root-first", "parent-first"])
def test_duplicate_spellings_on_one_ghes_host_give_one_node(
    tmp_path: Path, apm_binary_path: Path, root_first: bool
) -> None:
    """F: apm.yml Platform/x plus a transitive platform/x on the same GHES host."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    shared = _skill_repo(repositories, "x")
    parent = _skill_repo(
        repositories, "parent", [{"git": f"https://{GHES}/platform/x.git", "ref": "v1.0.0"}]
    )
    env = repositories.url_rewrite_subprocess_env_many(
        [
            (shared, f"https://{GHES}/Platform/x.git"),
            (shared, f"https://{GHES}/platform/x.git"),
            (parent, f"https://{GHES}/platform/parent.git"),
        ]
    )
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9", APM_E2E_TESTS="1"
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    deps = [
        {"git": f"https://{GHES}/Platform/x.git", "ref": "v1.0.0"},
        {"git": f"https://{GHES}/platform/parent.git", "ref": "v1.0.0"},
    ]
    dump_yaml(
        {
            "name": "c",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": deps if root_first else deps[::-1], "mcp": []},
        },
        project / "apm.yml",
    )
    result, _ = _run(apm_binary_path, project, env, GHES, "install")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(_rows(project, "/x")) == 1, _rows(project, "/x")


@pytest.mark.parametrize(
    ("host", "folds"), [("git.corp.test", False), ("github.com", True)], ids=["generic", "github"]
)
def test_case_pairs_follow_the_host_rule(
    tmp_path: Path, apm_binary_path: Path, host: str, folds: bool
) -> None:
    """B: a GitLab case pair stays two dependencies; a github.com pair is one.

    Two GitLab spellings would share one apm_modules slot, which APM refuses,
    so the second carries an alias; github.com folds them to one package.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    shared = _skill_repo(repositories, "repo")
    other = _skill_repo(repositories, "repo2")
    env = repositories.url_rewrite_subprocess_env_many(
        [(shared, f"https://{host}/Group/Repo.git"), (other, f"https://{host}/group/repo.git")]
    )
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9", APM_E2E_TESTS="1"
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "c",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {
                "apm": [
                    {"git": f"https://{host}/Group/Repo.git", "ref": "v1.0.0"},
                    {
                        "git": f"https://{host}/group/repo.git",
                        "ref": "v1.0.0",
                        **({} if folds else {"alias": "repo-lower"}),
                    },
                ],
                "mcp": [],
            },
        },
        project / "apm.yml",
    )
    result, _ = _run(apm_binary_path, project, env, None, "install")
    rows = _rows(project, "/repo") if (project / "apm.lock.yaml").exists() else []
    assert len(rows) == (1 if folds else 2), (rows, result.stdout + result.stderr)
