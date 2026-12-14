"""Installed-CLI contract: a targeted ``apm update`` on package-scoped tags (#6271).

Two ``git:`` + ``path:`` monorepo packages publish package-scoped tags
(``review-v1.0.0``, ``lint-v1.0.0``) and are declared with semver ranges. A
targeted ``apm update <review>`` must refresh review and resolve any other
Git semver range it still needs exactly as a plain ``apm update`` does.
Local bare remotes, an isolated HOME and URL rewrites keep it off the network.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import (
    GitCommit,
    LocalGitRepository,
    LocalGitRepositoryFactory,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I7"),
]

_SKILLS_REMOTE = "https://git.example.test/acme/skills.git"
_TOOLS_REMOTE = "https://git.example.test/acme/tools.git"
_DOCS_REMOTE = "https://git.example.test/acme/docs.git"
_REVIEW_PATH = "packages/review"
_LINT_PATH = "packages/lint"
_GUIDE_PATH = "packages/guide"
_REVIEW_KEY = "git.example.test/acme/skills/packages/review"
_REVIEW = {"git": _SKILLS_REMOTE, "path": _REVIEW_PATH, "ref": "^1.0.0"}
_LINT = {"git": _TOOLS_REMOTE, "path": _LINT_PATH, "ref": "^1.0.0"}
_GUIDE = {"git": _DOCS_REMOTE, "path": _GUIDE_PATH, "ref": "^1.0.0"}


@dataclass
class _World:
    env: dict[str, str]
    runner: ApmLifecycleRunner
    repositories: LocalGitRepositoryFactory
    skills: LocalGitRepository
    review_v1: GitCommit
    lint_v1: GitCommit
    guide_v1: GitCommit
    work_root: Path


def _write_package(root: Path, repo: str, package: str, release: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(f"name: {repo}\nversion: 1.0.0\n", encoding="utf-8")
    package_root = root / "packages" / package
    skill = package_root / ".apm" / "skills" / package
    skill.mkdir(parents=True, exist_ok=True)
    (package_root / "apm.yml").write_text(
        f"name: {package}\nversion: {release}\nincludes: auto\n", encoding="utf-8"
    )
    (skill / "SKILL.md").write_text(
        f"---\nname: {package}\ndescription: {package} skill.\n---\nRELEASE={release}\n",
        encoding="utf-8",
    )


def _world(tmp_path: Path, apm_binary_path: Path) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scoped", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    commits = {}
    created = {}
    for repo, package in (("skills", "review"), ("tools", "lint"), ("docs", "guide")):
        source = isolated.package_root / repo
        _write_package(source, repo, package, "1.0.0")
        created[repo] = repositories.create(repo, source_tree=source)
        commits[repo] = repositories.commit(created[repo], message=f"{package} 1.0.0")
        repositories.tag(created[repo], f"{package}-v1.0.0", commits[repo], annotated=True)
    env = repositories.url_rewrite_subprocess_env_many(
        (
            (created["skills"], _SKILLS_REMOTE),
            (created["tools"], _TOOLS_REMOTE),
            (created["docs"], _DOCS_REMOTE),
        )
    )
    env.update({"APM_NO_UPDATE_CHECK": "1", "NO_COLOR": "1"})
    return _World(
        env=env,
        runner=ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180),
        repositories=repositories,
        skills=created["skills"],
        review_v1=commits["skills"],
        lint_v1=commits["tools"],
        guide_v1=commits["docs"],
        work_root=isolated.work_root,
    )


def _publish_review(world: _World, release: str) -> GitCommit:
    _write_package(world.skills.worktree, "skills", "review", release)
    commit = world.repositories.commit(world.skills, message=f"review {release}")
    world.repositories.tag(world.skills, f"review-v{release}", commit, annotated=True)
    return commit


def _manifest(project: Path, *dependencies: dict) -> None:
    dump_yaml(
        {
            "name": "project",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": list(dependencies)},
        },
        project / "apm.yml",
    )


def _rows(project: Path) -> dict[str, dict]:
    lock = load_yaml(project / "apm.lock.yaml")
    return {entry["virtual_path"]: entry for entry in lock["dependencies"]}


def _ls_remotes(trace: Path, repository: str) -> int:
    lines = trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []
    return sum(1 for line in lines if "ls-remote" in line and repository in line)


def _tree(project: Path, root: str) -> dict[str, bytes]:
    base = project / root
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in base.rglob("*")
        if path.is_file()
    }


def test_a_targeted_update_leaves_a_declared_unlocked_sibling_unlocked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The fix's main risk: a sibling outside the target with no lock row yet.

    review and lint are installed on package-scoped tags; guide is then
    declared but never locked, and review publishes 1.1.0. ``apm update
    <review>`` reaches only review's subtree (#3649): review advances, lint's
    lock row stays byte-identical without its tags being listed, and guide
    gets no lock row and no deployed files, never a commitless row. A plain
    ``apm update`` on the same state locks guide; a second targeted run
    converges.
    """
    world = _world(tmp_path, apm_binary_path)
    targeted = world.work_root / "targeted"
    targeted.mkdir()
    _manifest(targeted, _REVIEW, _LINT)
    install = world.runner.run(("install", "--only", "apm"), cwd=targeted, env=world.env)
    assert install.returncode == 0, install.stdout + install.stderr
    assert set(_rows(targeted)) == {_REVIEW_PATH, _LINT_PATH}
    lint_row = _rows(targeted)[_LINT_PATH]

    _manifest(targeted, _REVIEW, _LINT, _GUIDE)
    review_v11 = _publish_review(world, "1.1.0")
    plain = world.work_root / "plain"
    shutil.copytree(targeted, plain, symlinks=True)

    trace = tmp_path / "targeted.trace"
    update = world.runner.run(
        ("update", _REVIEW_KEY, "--yes"),
        cwd=targeted,
        env={**world.env, "GIT_TRACE": str(trace)},
    )
    output = update.stdout + update.stderr
    assert "Available semver tags: []" not in output
    assert update.returncode == 0, output

    rows = _rows(targeted)
    assert set(rows) == {_REVIEW_PATH, _LINT_PATH}
    assert all(row.get("resolved_commit") for row in rows.values()), rows
    assert rows[_REVIEW_PATH]["resolved_ref"] == "review-v1.1.0"
    assert rows[_REVIEW_PATH]["resolved_commit"] == review_v11.sha
    assert rows[_LINT_PATH] == lint_row
    assert _ls_remotes(trace, "tools.git") == 0
    assert not (targeted / ".claude" / "skills" / "guide").exists()
    for name, release in (("review", "1.1.0"), ("lint", "1.0.0")):
        for relative in rows[f"packages/{name}"]["deployed_files"]:
            assert (targeted / relative).exists(), relative
        skill = targeted / ".claude" / "skills" / name / "SKILL.md"
        assert f"RELEASE={release}" in skill.read_text(encoding="utf-8")

    plain_update = world.runner.run(("update", "--yes"), cwd=plain, env=world.env)
    assert plain_update.returncode == 0, plain_update.stdout + plain_update.stderr
    plain_rows = _rows(plain)
    assert plain_rows[_GUIDE_PATH]["resolved_ref"] == "guide-v1.0.0"
    assert plain_rows[_GUIDE_PATH]["resolved_commit"] == world.guide_v1.sha
    assert plain_rows[_REVIEW_PATH]["resolved_commit"] == review_v11.sha
    guide_skill = plain / ".claude" / "skills" / "guide" / "SKILL.md"
    assert "RELEASE=1.0.0" in guide_skill.read_text(encoding="utf-8")

    lock_bytes = (targeted / "apm.lock.yaml").read_bytes()
    deployed = _tree(targeted, ".claude")
    again = world.runner.run(("update", _REVIEW_KEY, "--yes"), cwd=targeted, env=world.env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert (targeted / "apm.lock.yaml").read_bytes() == lock_bytes
    assert _tree(targeted, ".claude") == deployed
