"""A partial install of a re-spelled package keeps one lock entry (#7831).

An enterprise host keeps ``owner/repo`` casing in the lock key. After apm.yml
changes only that casing, a partial install must replace the package's row, not
add a second one, and must still retire the files its new version dropped.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_lock_identity_case_matrix import (
    GHES,
    _receipt_files,
    _run,
    _skill_repo,
    _world,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-reference.distinct_declarations_distinct_slots"),
]

# The hermetic worlds start from an empty environment; Windows needs these to run git.
_PLATFORM_ENV = {
    name: os.environ[name]
    for name in ("SYSTEMDRIVE", "SYSTEMROOT", "ALLUSERSPROFILE", "PATH", "PATHEXT")
    if os.name == "nt" and name in os.environ
}
_OTHER = f"{GHES}/Team/Other"


def _declare(project: Path, *entries: tuple[str, str | None]) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["dependencies"] = {
        "apm": [{"git": name, **({"ref": ref} if ref else {})} for name, ref in entries]
    }
    dump_yaml(manifest, project / "apm.yml")


def _lock(project: Path) -> LockFile:
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None
    return lock


def _owners(lock: LockFile) -> set[str]:
    return {owner for record in lock.deployment_ledger.records.values() for owner in record.owners}


def _release_without_notes(worktree: Path, env: dict[str, str]) -> None:
    """Publish v1.2.0 of the case-skill package without its notes.md."""
    for args in (
        ("rm", "--quiet", ".apm/skills/case-skill/notes.md"),
        ("commit", "--quiet", "-m", "v3"),
        ("tag", "v1.2.0"),
        ("push", "--quiet", "origin", "HEAD:refs/heads/main", "refs/tags/v1.2.0"),
    ):
        subprocess.run(("git", *args), cwd=worktree, env={**env, **_PLATFORM_ENV}, check=True)


def _publish_v3(worktree: Path, env: dict[str, str]) -> None:
    """Publish v1.2.0 of the case-skill package with a third body."""
    skill = worktree / ".apm" / "skills" / "case-skill" / "SKILL.md"
    skill.write_text("---\nname: case-skill\ndescription: d\n---\nbody v3\n", encoding="ascii")
    for args in (
        ("commit", "--quiet", "-am", "v3"),
        ("tag", "v1.2.0"),
        ("push", "--quiet", "origin", "HEAD:refs/heads/main", "refs/tags/v1.2.0"),
    ):
        subprocess.run(("git", *args), cwd=worktree, env={**env, **_PLATFORM_ENV}, check=True)


@pytest.mark.parametrize(
    "request_",
    [("org/repo",), ("org/repo#v1.2.0", "--skill", "*")],
    ids=["bare", "skill-reset"],
)
def test_respelled_package_replaces_its_row_and_retires_dropped_files(
    tmp_path: Path, apm_binary_path: Path, request_: tuple[str, ...]
) -> None:
    isolated, env, project = _world(tmp_path, [])
    env.update(_PLATFORM_ENV)
    skill = project / ".claude" / "skills" / "case-skill"
    _declare(project, ("Org/Repo", "v1.0.0"), ("Team/Other", "v1.0.0"))

    def apm(*args: str) -> None:
        result, _ = _run(apm_binary_path, project, env, GHES, *args)
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"{args}: {output}"
        assert output.isascii(), output

    apm("install")
    before = _lock(project)
    assert set(before.dependencies) == {f"{GHES}/Org/Repo", _OTHER}
    assert (skill / "notes.md").is_file()

    _release_without_notes(isolated.repository_root / "repo-worktree", isolated.subprocess_env())
    _declare(project, ("org/repo", "v1.2.0"), ("Team/Other", "v1.0.0"))
    apm("install", *request_)

    after = _lock(project)
    assert set(after.dependencies) == {f"{GHES}/org/repo", _OTHER}
    assert _owners(after) == {f"{GHES}/org/repo", _OTHER}
    assert after.dependencies[_OTHER].to_dict() == before.dependencies[_OTHER].to_dict()
    assert not (skill / "notes.md").exists()
    assert "body v2" in (skill / "SKILL.md").read_text(encoding="utf-8")
    apm("install", "--frozen")
    apm("audit", "--ci")


@pytest.mark.parametrize("respelled", ["Org/Repo", "org/repo"], ids=["same", "respelled"])
def test_locked_source_adoption_survives_the_respelling(
    tmp_path: Path, apm_binary_path: Path, respelled: str
) -> None:
    """Without receipts, APM fetches the locked commit to prove it wrote the files.

    The proof must hold while the partial install renames the row and again on
    the install after it, exactly as with an unchanged spelling.
    """
    isolated, env, project = _world(tmp_path, [])
    env.update(_PLATFORM_ENV)
    skill = project / ".claude" / "skills" / "case-skill" / "SKILL.md"

    def apm(*args: str) -> None:
        result, _ = _run(apm_binary_path, project, env, GHES, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"

    def forget_receipts() -> None:
        receipts = _receipt_files(isolated)
        assert receipts
        for path in receipts:
            path.unlink()

    _declare(project, ("Org/Repo", "v1.0.0"))
    apm("install")
    forget_receipts()
    _declare(project, (respelled, "v1.1.0"))
    apm("install", respelled)
    assert "body v2" in skill.read_text(encoding="utf-8")
    row = _lock(project).dependencies[f"{GHES}/{respelled}"]
    assert row.repo_url == respelled

    _publish_v3(isolated.repository_root / "repo-worktree", isolated.subprocess_env())
    forget_receipts()
    _declare(project, (respelled, "v1.2.0"))
    apm("install")
    assert "body v3" in skill.read_text(encoding="utf-8")
    assert set(_lock(project).dependencies) == {f"{GHES}/{respelled}"}


def test_a_child_the_respelled_parent_dropped_goes_and_one_it_keeps_stays(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Child rows name their parent in the old spelling; they must follow the rename."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    gone, kept = (
        {"git": f"https://{GHES}/Team/{name}.git", "ref": "v1.0.0"} for name in ("Gone", "Kept")
    )
    parent = _skill_repo(repositories, "parent", [gone, kept])
    package = load_yaml(parent.worktree / "apm.yml")
    package["dependencies"] = {"apm": [kept]}
    dump_yaml(package, parent.worktree / "apm.yml")
    repositories.tag(parent, "v1.1.0", repositories.commit(parent, message="v2"))
    env = repositories.url_rewrite_subprocess_env_many(
        [
            (parent, f"https://{GHES}/Org/Repo.git"),
            (parent, f"https://{GHES}/org/repo.git"),
            (_skill_repo(repositories, "gone"), gone["git"]),
            (_skill_repo(repositories, "kept"), kept["git"]),
        ]
    )
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9", APM_E2E_TESTS="1"
    )
    env.update(_PLATFORM_ENV)
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "consumer", "version": "1.0.0", "targets": ["claude"]}, project / "apm.yml")
    skills = project / ".claude" / "skills"

    def apm(*args: str) -> None:
        result, _ = _run(apm_binary_path, project, env, GHES, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"

    _declare(project, ("Org/Repo", "v1.0.0"))
    apm("install")
    assert set(_lock(project).dependencies) == {
        f"{GHES}/{name}" for name in ("Org/Repo", "Team/Gone", "Team/Kept")
    }
    assert (skills / "gone" / "SKILL.md").is_file()

    _declare(project, ("org/repo", "v1.1.0"))
    apm("install", "org/repo")

    after = _lock(project)
    assert set(after.dependencies) == _owners(after) == {f"{GHES}/org/repo", f"{GHES}/Team/Kept"}
    assert after.dependencies[f"{GHES}/Team/Kept"].resolved_by == "org/repo"
    assert not (skills / "gone" / "SKILL.md").exists()
    assert (skills / "kept" / "SKILL.md").is_file()
    apm("install", "--frozen")
    apm("audit", "--ci")


@pytest.mark.parametrize("ref", [None, "main"], ids=["unpinned", "branch"])
@pytest.mark.parametrize("respelled_by", ["project", "parent"])
def test_a_respelled_package_keeps_the_dependencies_of_its_locked_commit(
    tmp_path: Path, apm_binary_path: Path, respelled_by: str, ref: str | None
) -> None:
    """Upstream moved from A to B, and B needs other packages; the ref did not change.

    The graph must come from A, the commit the lock keeps. Built from B, it
    called A's dependency dropped and removed it. The package may be re-spelled
    by apm.yml or by a new version of the parent that declares it.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    needed, newer = (
        {"git": f"https://{GHES}/Team/{name}.git", "ref": "v1.0.0"} for name in ("Needed", "Newer")
    )
    moving = _skill_repo(repositories, "moving", [needed])
    pin = {"ref": ref} if ref else {}
    parent = _skill_repo(repositories, "parent", [{"git": f"https://{GHES}/Org/Repo.git", **pin}])
    package = load_yaml(parent.worktree / "apm.yml")
    package["dependencies"] = {"apm": [{"git": f"https://{GHES}/org/repo.git", **pin}]}
    dump_yaml(package, parent.worktree / "apm.yml")
    repositories.tag(parent, "v1.1.0", repositories.commit(parent, message="v2"))
    env = repositories.url_rewrite_subprocess_env_many(
        [
            (moving, f"https://{GHES}/Org/Repo.git"),
            (moving, f"https://{GHES}/org/repo.git"),
            (parent, f"https://{GHES}/Team/Parent.git"),
            (_skill_repo(repositories, "needed"), needed["git"]),
            (_skill_repo(repositories, "newer"), newer["git"]),
        ]
    )
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9", APM_E2E_TESTS="1"
    )
    env.update(_PLATFORM_ENV)
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml({"name": "consumer", "version": "1.0.0", "targets": ["claude"]}, project / "apm.yml")
    skills = project / ".claude" / "skills"

    def apm(*args: str) -> None:
        result, _ = _run(apm_binary_path, project, env, GHES, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"

    by_parent = respelled_by == "parent"
    _declare(project, ("Team/Parent", "v1.0.0") if by_parent else ("Org/Repo", ref))
    apm("install")
    before = _lock(project)
    commit_a = before.dependencies[f"{GHES}/Org/Repo"].resolved_commit
    assert (skills / "needed" / "SKILL.md").is_file()

    package = load_yaml(moving.worktree / "apm.yml")
    package["dependencies"] = {"apm": [newer]}
    dump_yaml(package, moving.worktree / "apm.yml")
    skill = moving.worktree / ".apm" / "skills" / "moving" / "SKILL.md"
    skill.write_text("---\nname: moving\ndescription: d\n---\nbody B\n", encoding="ascii")
    assert repositories.commit(moving, message="B").sha != commit_a
    shutil.rmtree(project / "apm_modules")  # the package has to be downloaded again

    _declare(project, ("Team/Parent", "v1.1.0") if by_parent else ("org/repo", ref))
    apm("install", "Team/Parent" if by_parent else "org/repo")

    after = _lock(project)
    expected = {f"{GHES}/org/repo", f"{GHES}/Team/Needed"}
    if by_parent:
        expected.add(f"{GHES}/Team/Parent")
    assert set(after.dependencies) == _owners(after) == expected
    assert after.dependencies[f"{GHES}/org/repo"].resolved_commit == commit_a
    assert "body B" not in (skills / "moving" / "SKILL.md").read_text(encoding="utf-8")
    assert (skills / "needed" / "SKILL.md").is_file()
    assert not (skills / "newer").exists()
    apm("install", "--frozen")
    apm("audit", "--ci")


def test_a_lock_that_already_holds_both_spellings_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The lock #7831 left behind: the old row beside the current one."""
    isolated, env, project = _world(tmp_path, [])
    env.update(_PLATFORM_ENV)
    lock_path = project / "apm.lock.yaml"
    notes = project / ".claude" / "skills" / "case-skill" / "notes.md"

    def apm(*args: str) -> None:
        result, _ = _run(apm_binary_path, project, env, GHES, *args)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"

    _declare(project, ("Org/Repo", "v1.0.0"))
    apm("install")
    both = load_yaml(lock_path)
    (old,) = both["dependencies"]
    both["dependencies"].append({**old, "repo_url": "org/repo"})
    dump_yaml(both, lock_path)
    assert set(_lock(project).dependencies) == {f"{GHES}/Org/Repo", f"{GHES}/org/repo"}

    _release_without_notes(isolated.repository_root / "repo-worktree", isolated.subprocess_env())
    _declare(project, ("org/repo", "v1.2.0"))
    apm("install", "org/repo")

    after = _lock(project)
    assert set(after.dependencies) == _owners(after) == {f"{GHES}/org/repo"}
    assert not notes.exists()
    apm("install", "--frozen")
    apm("audit", "--ci")


def test_control_partial_install_of_another_package_keeps_every_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _, env, project = _world(tmp_path, [])
    env.update(_PLATFORM_ENV)
    _declare(project, ("Org/Repo", "v1.0.0"), ("Team/Other", "v1.0.0"))
    result, _ = _run(apm_binary_path, project, env, GHES, "install")
    assert result.returncode == 0, result.stdout + result.stderr
    before = (project / "apm.lock.yaml").read_bytes()

    result, _ = _run(apm_binary_path, project, env, GHES, "install", "Team/Other")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / "apm.lock.yaml").read_bytes() == before


def test_control_packages_differing_only_in_case_stay_two_rows_where_case_counts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """On a host that is not GitHub, Org/Tool and org/tool are two packages."""
    host = "gitlab.corp.test"
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env={})
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    env = repositories.url_rewrite_subprocess_env_many(
        [
            (_skill_repo(repositories, "upper"), f"https://{host}/Org/Tool.git"),
            (_skill_repo(repositories, "lower"), f"https://{host}/org/tool.git"),
        ]
    )
    env.update(
        HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9", APM_E2E_TESTS="1"
    )
    env.update(_PLATFORM_ENV)
    project = isolated.work_root / "consumer"
    project.mkdir()
    upper = {"git": f"https://{host}/Org/Tool.git", "ref": "v1.0.0"}
    lower = {"git": f"https://{host}/org/tool.git", "ref": "v1.0.0", "alias": "lower-tool"}
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}

    def install(entries: list[dict], *args: str) -> None:
        dump_yaml({**manifest, "dependencies": {"apm": entries}}, project / "apm.yml")
        result, _ = _run(apm_binary_path, project, env, None, "install", *args)
        assert result.returncode == 0, result.stdout + result.stderr

    install([upper])
    assert set(_lock(project).dependencies) == {f"{host}/Org/Tool"}
    install([upper, lower], f"https://{host}/org/tool.git")

    after = _lock(project)
    assert set(after.dependencies) == {f"{host}/Org/Tool", f"{host}/org/tool"}
    assert _owners(after) == {f"{host}/Org/Tool", f"{host}/org/tool"}
    for name in ("upper", "lower"):
        assert (project / ".claude" / "skills" / name / "SKILL.md").is_file()
