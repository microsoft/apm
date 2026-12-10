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


_ECHO_SERVER = {"name": "echo-srv", "registry": False, "transport": "stdio", "command": "echo"}


def _world(tmp_path: Path, declared: list[str], *, mcp: bool = False):
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    repository = repositories.create("repo")
    skill = repository.worktree / ".apm" / "skills" / "case-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: case-skill\ndescription: d\n---\nbody\n", encoding="ascii")
    package = {"name": "case-skill", "version": "1.0.0"}
    if mcp:
        package["dependencies"] = {"mcp": [_ECHO_SERVER]}
    dump_yaml(package, repository.worktree / "apm.yml")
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


PREVIOUS_APM = os.environ.get("APM_PREVIOUS_BINARY_PATH")


def _skill_repo(repositories: LocalGitRepositoryFactory, name: str, deps: list[dict] = ()):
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


def _rows(lock_path: Path, suffix: str) -> list[str]:
    from apm_cli.deps.lockfile import LockFile

    lock = LockFile.read(lock_path)
    return sorted(
        dep.get_unique_key()
        for dep in lock.get_package_dependencies()
        if dep.repo_url.lower().endswith(suffix)
    )


def _as_written_by_0_40_0(lock: str) -> str:
    """The lock APM 0.40.0 wrote for the same install under GITHUB_HOST=ghes.corp.test.

    0.40.0 folded the GHES path: ``repo_url`` and every owner key lowercase, the
    declared spelling kept as ``materialization_repo_url``.
    """
    if "materialization_repo_url: Org/Repo" in lock:
        return lock  # already the 0.40.0 shape (an APM that still folds GHES)
    return lock.replace(
        "- repo_url: Org/Repo\n", "- repo_url: org/repo\n  materialization_repo_url: Org/Repo\n"
    ).replace(f"{GHES}/Org/Repo", f"{GHES}/org/repo")


@pytest.mark.parametrize("read_state", sorted(_STATES))
def test_a_lock_folded_under_github_host_upgrades_once(
    tmp_path: Path, apm_binary_path: Path, read_state: str
) -> None:
    """D: a 0.40.0 GHES row loads; frozen and audit agree; one install converges."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    installed, _ = _run(apm_binary_path, project, env, GHES, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = project / "apm.lock.yaml"
    current = lock_path.read_text(encoding="utf-8")
    lock_path.write_text(_as_written_by_0_40_0(current), encoding="utf-8")
    legacy = lock_path.read_bytes()
    skill = project / ".claude" / "skills" / "case-skill" / "SKILL.md"
    deployed = skill.read_bytes()
    host = _STATES[read_state]

    for args in (("audit", "--ci"), ("install", "--frozen")):
        result, _ = _run(apm_binary_path, project, env, host, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert lock_path.read_bytes() == legacy, f"{args} wrote the lock"
    converged, _ = _run(apm_binary_path, project, env, host, "install")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert lock_path.read_text(encoding="utf-8") == current, "one install restores the rule"
    rerun, _ = _run(apm_binary_path, project, env, host, "install")
    assert rerun.returncode == 0
    assert lock_path.read_text(encoding="utf-8") == current, "a rerun changes no bytes"
    assert skill.read_bytes() == deployed
    assert _rows(lock_path, "/repo") == [f"{GHES}/Org/Repo"]


@pytest.mark.skipif(not PREVIOUS_APM, reason="set APM_PREVIOUS_BINARY_PATH to an earlier apm")
@pytest.mark.parametrize("read_state", ["same", "unset"])
@pytest.mark.parametrize("write_state", ["same", "unset"])
def test_an_earlier_apm_reads_this_lock(
    tmp_path: Path, apm_binary_path: Path, write_state: str, read_state: str
) -> None:
    """E: the previous release reads this release's lock without a crash or re-key."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    written, _ = _run(apm_binary_path, project, env, _STATES[write_state], "install")
    assert written.returncode == 0
    lock = (project / "apm.lock.yaml").read_bytes()
    for args in (("audit", "--ci"), ("install", "--frozen")):
        result, _ = _run(Path(PREVIOUS_APM), project, env, _STATES[read_state], *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert (project / "apm.lock.yaml").read_bytes() == lock, args


@pytest.mark.parametrize("root_first", [True, False], ids=["root-first", "parent-first"])
def test_two_spellings_of_one_ghes_repo_are_refused_by_name(
    tmp_path: Path, apm_binary_path: Path, root_first: bool
) -> None:
    """F: apm.yml Platform/x plus a transitive platform/x on one GHES host.

    GHES paths keep their case, so the two spellings are two packages for one
    apm_modules slot: install refuses in one ASCII line naming both, and the
    hint it prints (an alias) makes the install succeed.
    """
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
    root = {"git": f"https://{GHES}/Platform/x.git", "ref": "v1.0.0"}
    deps = [root, {"git": f"https://{GHES}/platform/parent.git", "ref": "v1.0.0"}]

    def declare(entries: list[dict]) -> None:
        ordered = entries if root_first else entries[::-1]
        dump_yaml(
            {
                "name": "c",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": ordered, "mcp": []},
            },
            project / "apm.yml",
        )

    declare(deps)
    refused, _ = _run(apm_binary_path, project, env, GHES, "install")

    assert refused.returncode == 1
    assert not (project / "apm.lock.yaml").exists()
    output = refused.stdout + refused.stderr
    lines = [line for line in output.splitlines() if "would both install to" in line]
    assert len(lines) == 1, output
    assert f"{GHES}/Platform/x" in lines[0] and f"{GHES}/platform/x" in lines[0]
    assert "set 'alias:' on one" in lines[0]
    assert lines[0].isascii()

    # The printed hint: an alias gives one spelling its own directory.
    declare([{**root, "alias": "platform-x"}, deps[1]])
    healed, _ = _run(apm_binary_path, project, env, GHES, "install")
    assert healed.returncode == 0, healed.stdout + healed.stderr
    assert _rows(project / "apm.lock.yaml", "/x") == [f"{GHES}/Platform/x", f"{GHES}/platform/x"]


def test_user_scope_lock_is_independent_of_github_host(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """G: the same rule at user scope (-g), written and read under different GITHUB_HOST."""
    isolated, env, project = _world(tmp_path, ["Org/Repo"])
    user_root = isolated.home / ".apm"
    user_root.mkdir(parents=True, exist_ok=True)
    (user_root / "apm.yml").write_bytes((project / "apm.yml").read_bytes())
    installed, _ = _run(apm_binary_path, project, env, GHES, "install", "-g")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock = (user_root / "apm.lock.yaml").read_bytes()
    for host in (None, OTHER):
        for args in (("install", "-g", "--frozen"), ("install", "-g")):
            result, traced = _run(apm_binary_path, project, env, host, *args)
            assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
            assert (user_root / "apm.lock.yaml").read_bytes() == lock, args
            if host is None:
                assert not _leaks(traced + result.stdout + result.stderr), args
    assert _rows(user_root / "apm.lock.yaml", "/repo") == [f"{GHES}/Org/Repo"]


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
    lock_path = project / "apm.lock.yaml"
    rows = _rows(lock_path, "/repo") if lock_path.exists() else []
    assert len(rows) == (1 if folds else 2), (rows, result.stdout + result.stderr)


@pytest.mark.parametrize("state", sorted(_STATES))
@pytest.mark.parametrize(
    ("rule", "reason"),
    [
        ({"deny": [f"{GHES}/org/*"]}, f"denied by pattern: {GHES}/org/*"),
        ({"allow": [f"{GHES}/org/*"]}, "not in allowed sources"),
    ],
    ids=["deny-any-case", "allow-exact"],
)
def test_ghes_policy_case_rule_never_depends_on_github_host(
    tmp_path: Path, apm_binary_path: Path, state: str, rule: dict, reason: str
) -> None:
    """req-pl-018: a GHES deny matches any case, an allow matches exactly, in every env.

    A deny written lowercase still blocks the declared ``Org/Repo`` (no bypass by
    respelling); an allow written lowercase does not admit it (fails closed).
    """
    _, env, project = _world(tmp_path, ["Org/Repo"])
    policy = tmp_path / "policy.yml"
    dump_yaml({"name": "p", "version": "1", "enforcement": "block", "dependencies": rule}, policy)

    result, _ = _run(
        apm_binary_path, project, env, _STATES[state], "install", "--policy", str(policy)
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert reason in result.stdout + result.stderr
    assert not (project / "apm.lock.yaml").exists()
    assert not (project / ".claude").exists()


# -- MCP omission evidence across the upgrade (#5965, review) ------------------
# 0.40.x bound a parked server's evidence to the folded key. The #5418 re-key
# owner carries it to the declared spelling only when it verifies under the
# folded key; anything else stays unbound and must be selected again.


class _FoldedRow:
    """A lock row as 0.40.x keyed it under GITHUB_HOST=ghes.corp.test."""

    def __init__(self, row: object) -> None:
        self._row = row

    def get_unique_key(self) -> str:
        return f"{GHES}/org/repo"

    def __getattr__(self, name: str) -> object:
        return getattr(self._row, name)


def _legacy_only_apm_lock(tmp_path: Path, apm: Path) -> tuple[dict, Path, str, str]:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.mcp_config_view import _declaration_fingerprint
    from apm_cli.models.dependency.mcp import MCPDependency

    _, env, project = _world(tmp_path, ["Org/Repo"], mcp=True)
    installed, _ = _run(apm, project, env, GHES, "install", "--only", "apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = project / "apm.lock.yaml"
    current = lock_path.read_text(encoding="utf-8")
    (row,) = LockFile.from_yaml(current).get_package_dependencies()
    fresh = _declaration_fingerprint(row, MCPDependency.from_dict(dict(_ECHO_SERVER)))
    folded = _declaration_fingerprint(_FoldedRow(row), MCPDependency.from_dict(dict(_ECHO_SERVER)))
    assert f"declaration: {fresh}" in current and fresh != folded
    lock_path.write_text(_as_written_by_0_40_0(current).replace(fresh, folded), encoding="utf-8")
    return env, project, current, folded


@pytest.mark.parametrize("read_state", sorted(_STATES))
def test_parked_mcp_evidence_follows_the_upgrade(
    tmp_path: Path, apm_binary_path: Path, read_state: str
) -> None:
    """Evidence bound to the folded key verifies; one --only apm install rebinds it."""
    env, project, current, _ = _legacy_only_apm_lock(tmp_path, apm_binary_path)
    lock_path = project / "apm.lock.yaml"
    legacy = lock_path.read_bytes()
    host = _STATES[read_state]

    for args in (("audit", "--ci"), ("install", "--frozen", "--only", "apm")):
        result, _ = _run(apm_binary_path, project, env, host, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
        assert "MCP selection is unknown" not in result.stdout + result.stderr
        assert lock_path.read_bytes() == legacy, f"{args} wrote the lock"
    converged, _ = _run(apm_binary_path, project, env, host, "install", "--only", "apm")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert lock_path.read_text(encoding="utf-8") == current, "one install rebinds the evidence"


def test_forged_parked_mcp_evidence_stays_unbound(tmp_path: Path, apm_binary_path: Path) -> None:
    """A stored value that is not the folded-key fingerprint is never carried."""
    env, project, _, folded = _legacy_only_apm_lock(tmp_path, apm_binary_path)
    lock_path = project / "apm.lock.yaml"
    forged = "sha256:" + "0" * 64
    lock_path.write_text(
        lock_path.read_text(encoding="utf-8").replace(folded, forged), encoding="utf-8"
    )

    audit, _ = _run(
        apm_binary_path, project, env, None, "audit", "--ci", "--no-policy", "--no-fail-fast"
    )

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert "omission evidence is missing, damaged or stale" in " ".join(output.split())
