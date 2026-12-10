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


if os.environ.get("SPIKE_DEBUG"):  # pragma: no cover

    def test_debug_lock(tmp_path: Path, apm_binary_path: Path) -> None:
        _, env, project = _world(tmp_path, ["Org/Repo"])
        r, _ = _run(apm_binary_path, project, env, GHES, "install")
        print(r.stdout, r.stderr, (project / "apm.lock.yaml").read_text())
