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
import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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
    (skill.parent / "notes.md").write_text("notes\n", encoding="ascii")
    package = {"name": "case-skill", "version": "1.0.0"}
    if mcp:
        package["dependencies"] = {"mcp": [_ECHO_SERVER]}
    dump_yaml(package, repository.worktree / "apm.yml")
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="v1"))
    skill.write_text("---\nname: case-skill\ndescription: d\n---\nbody v2\n", encoding="ascii")
    (skill.parent / "notes.md").write_text("notes v2\n", encoding="ascii")
    repositories.tag(repository, "v1.1.0", repositories.commit(repository, message="v2"))
    other = repositories.create("other")
    other_skill = other.worktree / ".apm" / "skills" / "other-skill" / "SKILL.md"
    other_skill.parent.mkdir(parents=True)
    other_skill.write_text("---\nname: other-skill\ndescription: d\n---\nother\n", encoding="ascii")
    dump_yaml({"name": "other-skill", "version": "1.0.0"}, other.worktree / "apm.yml")
    repositories.tag(other, "v1.0.0", repositories.commit(other, message="v1"))
    env = repositories.url_rewrite_subprocess_env_many(
        [(repository, f"https://{GHES}/{spelling}.git") for spelling in SPELLINGS]
        + [(other, f"https://{GHES}/Team/Other.git")]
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


# -- deployment receipts across the upgrade (#5965, review; AUD C1-C6) ---------
# 0.40.x bound each receipt to the folded owner key. One plain install proves
# them under that key and carries them to the declared spelling after the lock
# commits (the #5418 carry); nothing else moves trust.


def _receipt_files(isolated: IsolatedApmEnvironment) -> list[Path]:
    return sorted(isolated.root.rglob("deployment-receipts/*.json"))


def _fold_receipts(isolated: IsolatedApmEnvironment) -> list[Path]:
    """Rewrite the receipts as 0.40.x bound them: to the folded owner key."""
    files = _receipt_files(isolated)
    assert files, "the install must leave receipts"
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert f"{GHES}/Org/Repo" in text
        path.write_text(text.replace(f"{GHES}/Org/Repo", f"{GHES}/org/repo"), encoding="utf-8")
    return files


def _legacy_world(tmp_path: Path, apm: Path, *, user: bool = False):
    isolated, env, project = _world(tmp_path, ["Org/Repo"])
    scope: tuple[str, ...] = ("-g",) if user else ()
    root = isolated.home / ".apm" if user else project
    if user:
        root.mkdir(parents=True, exist_ok=True)
        (root / "apm.yml").write_bytes((project / "apm.yml").read_bytes())
    installed, _ = _run(apm, project, env, GHES, "install", *scope)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = root / "apm.lock.yaml"
    current = lock_path.read_text(encoding="utf-8")
    lock_path.write_text(_as_written_by_0_40_0(current), encoding="utf-8")
    receipts = _fold_receipts(isolated)
    skill = (
        (isolated.home / ".claude" if user else project / ".claude")
        / "skills"
        / "case-skill"
        / "SKILL.md"
    )
    assert skill.is_file()
    return isolated, env, project, scope, lock_path, current, receipts, skill


def _bump(isolated: IsolatedApmEnvironment, project: Path, *, user: bool = False) -> None:
    manifest = isolated.home / ".apm" / "apm.yml" if user else project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("v1.0.0", "v1.1.0"))


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
def test_an_update_overwrites_files_its_folded_receipts_prove(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """C1/C5: the upgrade install trusts proven receipts; uninstall then retires the files."""
    isolated, env, project, scope, _, _, receipts, skill = _legacy_world(
        tmp_path, apm_binary_path, user=user
    )
    _bump(isolated, project, user=user)

    installed, _ = _run(apm_binary_path, project, env, None, "install", *scope)

    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert skill.read_text(encoding="ascii").endswith("body v2\n")
    assert (skill.parent / "notes.md").read_text(encoding="ascii") == "notes v2\n"
    for path in receipts:
        text = path.read_text(encoding="utf-8")
        assert f"{GHES}/Org/Repo" in text and f"{GHES}/org/repo" not in text, path
    removed, _ = _run(
        apm_binary_path, project, env, None, "uninstall", f"https://{GHES}/Org/Repo.git", *scope
    )
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert not skill.exists(), "a carried receipt lets uninstall retire the file"


def _forge(receipts: list[Path], suffix: str = "") -> None:
    """Bind receipts to a claim signature the lock does not hold."""
    for path in receipts:
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, binding in data["bindings"].items():
            if key.endswith(suffix):
                binding[1] = binding[1].replace("case-skill", "case-skilX")
        path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("damage", ["none", "forged", "mixed"])
def test_only_a_fully_proven_rename_reaches_the_session(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """C2/A3: the proof gate admits the whole rename or none of it, on 0.40.x receipts."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_legacy_identity import legacy_keyed_view
    from apm_cli.install.phases.lockfile_rekey import LegacyReceiptCarry

    _, env, project, _, lock_path, _, receipts, _ = _legacy_world(tmp_path, apm_binary_path)
    if damage != "none":
        _forge(receipts, "/notes.md" if damage == "mixed" else "")
    for name in ("HOME", "APM_HOME"):
        monkeypatch.setenv(name, env[name])
    lock = LockFile.from_yaml(lock_path.read_text(encoding="utf-8"))
    carry = LegacyReceiptCarry(project.resolve(), InstallScope.PROJECT)

    carry.prove(legacy_keyed_view(lock), lock.legacy_identity_renames)

    expected = {f"{GHES}/org/repo": f"{GHES}/Org/Repo"} if damage == "none" else {}
    assert carry.renames == expected
    assert all(f"{GHES}/org/repo" in path.read_text(encoding="utf-8") for path in receipts)


def test_a_proven_receipt_never_vouches_for_edited_bytes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A1: the alias replaces only the owner check; edited bytes stay the user's."""
    isolated, env, project, _, _, _, _, skill = _legacy_world(tmp_path, apm_binary_path)
    skill.write_text(skill.read_text(encoding="ascii") + "my edit\n", encoding="ascii")
    edited = skill.read_bytes()
    _bump(isolated, project)

    installed, _ = _run(apm_binary_path, project, env, None, "install")

    output = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 1, output
    assert (
        "Kept .claude/skills/case-skill/SKILL.md: it was modified since APM deployed it"
    ) in output, output
    assert skill.read_bytes() == edited


def test_a_failed_upgrade_install_keeps_folded_receipts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C4/A4: a later package fails after the first one's writes; nothing moves."""
    isolated, env, project, _, lock_path, _, receipts, _ = _legacy_world(tmp_path, apm_binary_path)
    _bump(isolated, project)
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "  mcp: []", f"  - git: https://{GHES}/Team/Other.git\n    ref: v1.0.0\n  mcp: []"
        ),
        encoding="utf-8",
    )
    user_file = project / ".claude" / "skills" / "other-skill" / "SKILL.md"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("mine\n", encoding="ascii")
    before = (lock_path.read_bytes(), {path: path.read_bytes() for path in receipts})

    failed, _ = _run(apm_binary_path, project, env, None, "install")

    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert user_file.read_text(encoding="ascii") == "mine\n"
    assert lock_path.read_bytes() == before[0]
    for path in receipts:
        text = path.read_text(encoding="utf-8")
        assert f"{GHES}/org/repo" in text and f"{GHES}/Org/Repo" not in text, output


def test_dry_run_on_a_folded_lock_writes_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """A5: a dry run builds no trust and changes no byte."""
    isolated, env, project, _, lock_path, _, receipts, skill = _legacy_world(
        tmp_path, apm_binary_path
    )
    _bump(isolated, project)
    before = (lock_path.read_bytes(), skill.read_bytes(), [p.read_bytes() for p in receipts])

    preview, _ = _run(apm_binary_path, project, env, None, "install", "--dry-run")

    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert (
        lock_path.read_bytes(),
        skill.read_bytes(),
        [p.read_bytes() for p in receipts],
    ) == before


@pytest.mark.parametrize("deployments", [False, True], ids=["plain", "with-deployments"])
def test_a_folded_row_beside_its_declared_spelling_is_refused(
    tmp_path: Path, apm_binary_path: Path, deployments: bool
) -> None:
    """C3: two rows for one GHES package never merge; every command refuses by name."""
    _, env, project = _world(tmp_path, ["Org/Repo"])
    installed, _ = _run(apm_binary_path, project, env, GHES, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = project / "apm.lock.yaml"
    folded = (
        f"- repo_url: org/repo\n  materialization_repo_url: Org/Repo\n  host: {GHES}\n"
        f"  resolved_commit: {'f' * 40}\n"
    )
    text = lock_path.read_text(encoding="utf-8").replace(
        "dependencies:\n", "dependencies:\n" + folded, 1
    )
    if deployments:
        claim = (
            "- kind: project-relative\n  target: claude\n  value: .claude/skills/a/SKILL.md\n"
            f"  scope: project\n  owners: [{GHES}/org/repo]\n  active_owner: {GHES}/org/repo\n"
        )
        assert "deployments:\n" in text
        text = text.replace("deployments:\n", "deployments:\n" + claim, 1)
    lock_path.write_text(text, encoding="utf-8")
    before = lock_path.read_bytes()
    skill = project / ".claude" / "skills" / "case-skill" / "SKILL.md"
    deployed = skill.read_bytes()

    for args in (("install",), ("install", "--frozen"), ("audit", "--ci")):
        result, _ = _run(apm_binary_path, project, env, None, *args)
        output = " ".join((result.stdout + result.stderr).split())
        assert result.returncode != 0, f"{args}: {output}"
        assert (
            f"apm.lock.yaml records package {GHES}/Org/Repo twice: as {GHES}/org/repo and as "
            f"{GHES}/Org/Repo. Move apm.lock.yaml aside, then run 'apm install' to "
            "regenerate apm.lock.yaml."
        ) in output, f"{args}: {output}"
        assert lock_path.read_bytes() == before, args
    assert skill.read_bytes() == deployed
    # The printed hint, executed: the lock regenerates with one row.
    lock_path.rename(project / "apm.lock.yaml.aside")
    regenerated, _ = _run(apm_binary_path, project, env, None, "install")
    assert regenerated.returncode == 0, regenerated.stdout + regenerated.stderr
    assert _rows(lock_path, "/repo") == [f"{GHES}/Org/Repo"]


def test_frozen_and_audit_agree_before_the_one_rewrite(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C6: a not-yet-rewritten lock with folded receipts; then the printed hint converges."""
    _, env, project, _, lock_path, current, receipts, skill = _legacy_world(
        tmp_path, apm_binary_path
    )
    legacy = lock_path.read_bytes()
    deployed = skill.read_bytes()

    frozen, _ = _run(apm_binary_path, project, env, None, "install", "--frozen")
    audit, _ = _run(apm_binary_path, project, env, None, "audit", "--ci")
    # Unchanged files need no trusted hash: both accept the legacy lock as locked.
    assert (frozen.returncode, audit.returncode) == (0, 0), frozen.stdout + audit.stdout
    assert lock_path.read_bytes() == legacy and skill.read_bytes() == deployed

    converged, _ = _run(apm_binary_path, project, env, None, "install")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert lock_path.read_text(encoding="utf-8") == current
    assert all(f"{GHES}/org/repo" not in p.read_text(encoding="utf-8") for p in receipts)
    rewritten = (lock_path.read_bytes(), {p: p.read_bytes() for p in receipts})
    for args in (("install", "--frozen"), ("audit", "--ci"), ("install",)):
        result, _ = _run(apm_binary_path, project, env, None, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
    assert (lock_path.read_bytes(), {p: p.read_bytes() for p in receipts}) == rewritten


def test_in_run_trust_never_reaches_disk(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A4 (N3): a flush after admitting a proven rename persists only real writes."""
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    _, env, project, _, lock_path, _, receipts, skill = _legacy_world(tmp_path, apm_binary_path)
    for name in ("HOME", "APM_HOME"):
        monkeypatch.setenv(name, env[name])
    lock = LockFile.from_yaml(lock_path.read_text(encoding="utf-8"))
    targets = [KNOWN_TARGETS["claude"]]
    root = project.resolve()
    (state,) = receipts
    recorded = json.loads(state.read_text(encoding="utf-8"))
    (key,) = [k for k in recorded["bindings"] if k.endswith("/case-skill/SKILL.md")]

    session = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock)
    assert session.baseline(skill, targets) is None, "unproven: no trust"
    session.admit_proven_renames(lock.legacy_identity_renames)
    assert session.baseline(skill, targets) is not None, "proven: trusted this run"
    other = project / ".claude" / "skills" / "other-skill" / "SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\nname: other-skill\ndescription: d\n---\nother\n", encoding="ascii")
    session.record({other: compute_file_hash(other)}, targets, f"{GHES}/Org/Repo")
    session.flush()

    persisted = json.loads(state.read_text(encoding="utf-8"))
    assert any(k.endswith("/other-skill/SKILL.md") for k in persisted["bindings"])
    assert persisted["bindings"][key] == recorded["bindings"][key]
    row = next(r for r in persisted["records"] if r["value"].endswith("case-skill/SKILL.md"))
    old = next(r for r in recorded["records"] if r["value"].endswith("case-skill/SKILL.md"))
    assert (row["owners"], row["active_owner"]) == (old["owners"], old["active_owner"])
    assert row["active_owner"] == f"{GHES}/org/repo"
    fresh = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock)
    assert fresh.baseline(skill, targets) is None, "the trust ended with the run"


def test_only_the_ghes_fold_is_trusted_in_the_upgrade_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """N1c: a #5418 local re-key in the same install borrows no in-run trust.

    The GHES fold's proven receipts let its update overwrite; the local
    package's re-keyed receipts are carried only after a commit, so its
    changed file is refused and nothing is written (I5/I7). The printed hint
    then converges.
    """
    isolated, env, project = _world(tmp_path, ["Org/Repo"])
    root = isolated.work_root
    packages = root / "packages"
    local_skill = packages / "lib-b" / ".apm" / "skills" / "lib-b-skill" / "SKILL.md"
    local_skill.parent.mkdir(parents=True)
    local_skill.write_text("---\nname: lib-b-skill\ndescription: d\n---\nv1\n", encoding="ascii")
    dump_yaml({"name": "lib-b", "version": "1.0.0"}, packages / "lib-b" / "apm.yml")
    a_skill = packages / "lib-a" / ".apm" / "skills" / "lib-a-skill" / "SKILL.md"
    a_skill.parent.mkdir(parents=True)
    a_skill.write_text("---\nname: lib-a-skill\ndescription: d\n---\na\n", encoding="ascii")
    dump_yaml(
        {"name": "lib-a", "version": "1.0.0", "dependencies": {"apm": ["../lib-b"]}},
        packages / "lib-a" / "apm.yml",
    )
    manifest = load_yaml(project / "apm.yml")
    manifest["dependencies"]["apm"].append("../packages/lib-a")
    dump_yaml(manifest, project / "apm.yml")
    # Pre-#5418: with HOME at the workspace root the transitive local is absolute.
    before_5418 = {**env, "HOME": str(root), "USERPROFILE": str(root)}
    installed, _ = _run(apm_binary_path, project, before_5418, GHES, "install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = project / "apm.lock.yaml"
    text = lock_path.read_text(encoding="utf-8")
    (anchor,) = [
        row["anchored_local_path"]
        for row in load_yaml(lock_path)["dependencies"]
        if row.get("name") == "lib-b"
    ]
    assert Path(anchor).is_absolute(), anchor
    lock_path.write_text(_as_written_by_0_40_0(text), encoding="utf-8")
    receipts = _fold_receipts(isolated)
    subprocess.run(["git", "init", "-q", "--initial-branch=main", str(root)], check=True)
    local_skill.write_text("---\nname: lib-b-skill\ndescription: d\n---\nv2\n", encoding="ascii")
    _bump(isolated, project)
    deployed = project / ".claude" / "skills"
    before = (
        lock_path.read_bytes(),
        [path.read_bytes() for path in receipts],
        {p: p.read_bytes() for p in sorted(deployed.rglob("*.md"))},
    )

    refused, _ = _run(apm_binary_path, project, env, None, "install")

    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, output
    assert "Skipped .claude/skills/lib-b-skill/SKILL.md: no trustworthy" in output, output
    assert "case-skill" not in output, "the proven GHES fold is trusted in the same run"
    assert output.count("[x] 1 package failed") == 1, output
    after = (
        lock_path.read_bytes(),
        [path.read_bytes() for path in receipts],
        {p: p.read_bytes() for p in sorted(deployed.rglob("*.md"))},
    )
    assert after == before

    # The printed hint, executed.
    (deployed / "lib-b-skill").rename(project / "lib-b-skill.aside")
    converged, _ = _run(apm_binary_path, project, env, None, "install")
    assert converged.returncode == 0, converged.stdout + converged.stderr
    assert (deployed / "lib-b-skill" / "SKILL.md").read_text(encoding="ascii").endswith("v2\n")
    assert (deployed / "case-skill" / "SKILL.md").read_text(encoding="ascii").endswith("body v2\n")
