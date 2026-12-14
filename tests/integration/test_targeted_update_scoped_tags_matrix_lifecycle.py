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
_QUIET = {"APM_NO_UPDATE_CHECK": "1", "NO_COLOR": "1"}


@dataclass
class _World:
    env: dict[str, str]
    runner: ApmLifecycleRunner
    repositories: LocalGitRepositoryFactory
    skills: LocalGitRepository
    rewrites: tuple[tuple[LocalGitRepository, str], ...]
    review_v1: GitCommit
    lint_v1: GitCommit
    guide_v1: GitCommit
    work_root: Path


def _write_package(
    root: Path, repo: str, package: str, release: str, needs: tuple[dict, ...] = ()
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(f"name: {repo}\nversion: 1.0.0\n", encoding="utf-8")
    package_root = root / "packages" / package
    skill = package_root / ".apm" / "skills" / package
    skill.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"name": package, "version": release, "includes": "auto"}
    if needs:
        manifest["dependencies"] = {"apm": list(needs)}
    dump_yaml(manifest, package_root / "apm.yml")
    (skill / "SKILL.md").write_text(
        f"---\nname: {package}\ndescription: {package} skill.\n---\nRELEASE={release}\n",
        encoding="utf-8",
    )


def _world(
    tmp_path: Path, apm_binary_path: Path, needs: dict[str, tuple[dict, ...]] | None = None
) -> _World:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scoped", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    commits = {}
    created = {}
    for repo, package in (("skills", "review"), ("tools", "lint"), ("docs", "guide")):
        source = isolated.package_root / repo
        _write_package(source, repo, package, "1.0.0", (needs or {}).get(package, ()))
        created[repo] = repositories.create(repo, source_tree=source)
        commits[repo] = repositories.commit(created[repo], message=f"{package} 1.0.0")
        repositories.tag(created[repo], f"{package}-v1.0.0", commits[repo], annotated=True)
    rewrites = (
        (created["skills"], _SKILLS_REMOTE),
        (created["tools"], _TOOLS_REMOTE),
        (created["docs"], _DOCS_REMOTE),
    )
    env = {**repositories.url_rewrite_subprocess_env_many(rewrites), **_QUIET}
    return _World(
        env=env,
        runner=ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180),
        repositories=repositories,
        skills=created["skills"],
        rewrites=rewrites,
        review_v1=commits["skills"],
        lint_v1=commits["tools"],
        guide_v1=commits["docs"],
        work_root=isolated.work_root,
    )


def _publish(world: _World, package: str, release: str, needs: tuple[dict, ...] = ()) -> GitCommit:
    repo = {"review": "skills", "lint": "tools", "guide": "docs"}[package]
    repository = next(r for r, remote in world.rewrites if remote.endswith(f"/{repo}.git"))
    _write_package(repository.worktree, repo, package, release, needs)
    commit = world.repositories.commit(repository, message=f"{package} {release}")
    world.repositories.tag(repository, f"{package}-v{release}", commit, annotated=True)
    return commit


def _manifest(project: Path, *dependencies: dict, marketplaces: list | None = None) -> None:
    manifest = {"name": "project", "version": "0.1.0", "targets": ["claude"]}
    if marketplaces:
        manifest["marketplaces"] = marketplaces
    manifest["dependencies"] = {"apm": list(dependencies)}
    dump_yaml(manifest, project / "apm.yml")


def _rows(project: Path) -> dict[str, dict]:
    lock = load_yaml(project / "apm.lock.yaml")
    return {entry["virtual_path"]: entry for entry in lock["dependencies"]}


def _ls_remotes(trace: Path, repository: str) -> int:
    """Count ``git ls-remote`` calls naming ``acme/<repository>``, with or without ``.git``."""
    lines = trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []
    return sum(1 for line in lines if "ls-remote" in line and f"acme/{repository}" in line)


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
    review_v11 = _publish(world, "review", "1.1.0")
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
    assert _ls_remotes(trace, "tools") == 0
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


_MARKETPLACE_REMOTE = "https://git.example.test/acme/marketplace.git"
_MARKETPLACES = [{"name": "acme", "source": _MARKETPLACE_REMOTE, "ref": "v1.0.0"}]


def _publish_marketplace(world: _World) -> None:
    """Publish a catalog listing review with ``tag_pattern: review-v{version}``."""
    source = world.work_root / "marketplace-source"
    source.mkdir()
    dump_yaml(
        {
            "name": "acme-marketplace",
            "version": "1.0.0",
            "license": "MIT",
            "marketplace": {
                "owner": {"name": "acme"},
                "outputs": {"claude": {}},
                "packages": [
                    {
                        "name": "review",
                        "source": _SKILLS_REMOTE,
                        "subdir": _REVIEW_PATH,
                        "version": "^1.0.0",
                        "tag_pattern": "review-v{version}",
                    }
                ],
            },
        },
        source / "apm.yml",
    )
    marketplace = world.repositories.create("marketplace", source_tree=source)
    pack = world.runner.run(("pack",), cwd=marketplace.worktree, env=world.env)
    assert pack.returncode == 0, pack.stdout + pack.stderr
    commit = world.repositories.commit(marketplace, message="catalog")
    world.repositories.tag(marketplace, "v1.0.0", commit, annotated=True)
    world.env = {
        **world.repositories.url_rewrite_subprocess_env_many(
            (*world.rewrites, (marketplace, _MARKETPLACE_REMOTE))
        ),
        **_QUIET,
    }


_KEYS = {
    "review": "review",
    "lint": "git.example.test/acme/tools/packages/lint",
}


@pytest.mark.parametrize("target", ["review", "lint"])
def test_a_targeted_update_beside_a_marketplace_tag_pattern_package_advances_only_the_target(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """E2: review comes from a catalog with ``tag_pattern``; lint is a git + path range.

    With either package as the target, the target advances to its 1.1.0
    package-scoped tag (commit and deployed files), the other keeps its lock
    row byte-identical without its tags being listed, and a second run
    converges.
    """
    world = _world(tmp_path, apm_binary_path)
    _publish_marketplace(world)
    project = world.work_root / "e2"
    project.mkdir()
    review = {"name": "review", "marketplace": "acme", "version": "^1.0.0"}
    _manifest(project, review, _LINT, marketplaces=_MARKETPLACES)
    install = world.runner.run(("install", "--only", "apm"), cwd=project, env=world.env)
    assert install.returncode == 0, install.stdout + install.stderr
    before = _rows(project)
    assert {row["resolved_ref"] for row in before.values()} == {"review-v1.0.0", "lint-v1.0.0"}
    other = "lint" if target == "review" else "review"
    released = _publish(world, target, "1.1.0")

    trace = tmp_path / "e2.trace"
    update = world.runner.run(
        ("update", _KEYS[target], "--yes"),
        cwd=project,
        env={**world.env, "GIT_TRACE": str(trace)},
    )
    output = update.stdout + update.stderr
    assert "Available semver tags: []" not in output
    assert update.returncode == 0, output

    rows = _rows(project)
    assert rows[f"packages/{target}"]["resolved_ref"] == f"{target}-v1.1.0"
    assert rows[f"packages/{target}"]["resolved_commit"] == released.sha
    assert rows[f"packages/{other}"] == before[f"packages/{other}"]
    if other == "lint":
        assert _ls_remotes(trace, "tools") == 0
    for name, release in ((target, "1.1.0"), (other, "1.0.0")):
        for relative in rows[f"packages/{name}"]["deployed_files"]:
            assert (project / relative).exists(), relative
        skill = project / ".claude" / "skills" / name / "SKILL.md"
        assert f"RELEASE={release}" in skill.read_text(encoding="utf-8")

    lock_bytes = (project / "apm.lock.yaml").read_bytes()
    deployed = _tree(project, ".claude")
    again = world.runner.run(("update", _KEYS[target], "--yes"), cwd=project, env=world.env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
    assert _tree(project, ".claude") == deployed


def test_a_targeted_update_of_a_single_package_scoped_dependency_advances_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """E0 control: one git + path range on package-scoped tags updates as on main."""
    world = _world(tmp_path, apm_binary_path)
    project = world.work_root / "e0"
    project.mkdir()
    _manifest(project, _REVIEW)
    install = world.runner.run(("install", "--only", "apm"), cwd=project, env=world.env)
    assert install.returncode == 0, install.stdout + install.stderr
    released = _publish(world, "review", "1.1.0")

    update = world.runner.run(("update", _REVIEW_KEY, "--yes"), cwd=project, env=world.env)
    assert update.returncode == 0, update.stdout + update.stderr
    row = _rows(project)[_REVIEW_PATH]
    assert (row["resolved_ref"], row["resolved_commit"]) == ("review-v1.1.0", released.sha)
    skill = project / ".claude" / "skills" / "review" / "SKILL.md"
    assert "RELEASE=1.1.0" in skill.read_text(encoding="utf-8")


def test_a_targeted_update_bumps_a_shared_child_its_new_version_needs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A selected parent whose new version needs a compatible bump of a shared child.

    review and lint both depend on guide ``^1.0.0``. review 1.1.0 needs guide
    ``^1.1.0``, which lint's range also accepts. ``apm update <review>`` moves
    review and guide to 1.1.0 and keeps lint's lock row byte-identical without
    listing its tags; a second run converges.
    """
    needs_guide = {**_GUIDE, "ref": "^1.0.0"}
    world = _world(
        tmp_path, apm_binary_path, needs={"review": (needs_guide,), "lint": (needs_guide,)}
    )
    project = world.work_root / "shared"
    project.mkdir()
    _manifest(project, _REVIEW, _LINT)
    install = world.runner.run(("install", "--only", "apm"), cwd=project, env=world.env)
    assert install.returncode == 0, install.stdout + install.stderr
    before = _rows(project)
    assert before[_GUIDE_PATH]["resolved_ref"] == "guide-v1.0.0"

    guide_v11 = _publish(world, "guide", "1.1.0")
    review_v11 = _publish(world, "review", "1.1.0", ({**_GUIDE, "ref": "^1.1.0"},))
    trace = tmp_path / "shared.trace"
    update = world.runner.run(
        ("update", _REVIEW_KEY, "--yes"),
        cwd=project,
        env={**world.env, "GIT_TRACE": str(trace)},
    )
    output = update.stdout + update.stderr
    assert "Available semver tags: []" not in output
    assert update.returncode == 0, output

    rows = _rows(project)
    assert (rows[_REVIEW_PATH]["resolved_ref"], rows[_REVIEW_PATH]["resolved_commit"]) == (
        "review-v1.1.0",
        review_v11.sha,
    )
    assert (rows[_GUIDE_PATH]["resolved_ref"], rows[_GUIDE_PATH]["resolved_commit"]) == (
        "guide-v1.1.0",
        guide_v11.sha,
    )
    assert rows[_LINT_PATH] == before[_LINT_PATH]
    assert _ls_remotes(trace, "tools") == 0
    for name, release in (("review", "1.1.0"), ("guide", "1.1.0"), ("lint", "1.0.0")):
        for relative in rows[f"packages/{name}"]["deployed_files"]:
            assert (project / relative).exists(), relative
        skill = project / ".claude" / "skills" / name / "SKILL.md"
        assert f"RELEASE={release}" in skill.read_text(encoding="utf-8")

    lock_bytes = (project / "apm.lock.yaml").read_bytes()
    deployed = _tree(project, ".claude")
    again = world.runner.run(("update", _REVIEW_KEY, "--yes"), cwd=project, env=world.env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
    assert _tree(project, ".claude") == deployed


@pytest.mark.xfail(strict=True, reason="#6271 follow-up (0.41 marketplace sibling scoping)")
def test_a_targeted_update_never_lists_an_unselected_marketplace_siblings_tags(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """E2 with lint as the target: review, from a catalog, is not selected.

    ``apm update <lint>`` must not run ``git ls-remote`` against review's
    repository: review's lock row is reused, so its tags are never listed.
    """
    world = _world(tmp_path, apm_binary_path)
    _publish_marketplace(world)
    project = world.work_root / "e2-lint"
    project.mkdir()
    review = {"name": "review", "marketplace": "acme", "version": "^1.0.0"}
    _manifest(project, review, _LINT, marketplaces=_MARKETPLACES)
    install = world.runner.run(("install", "--only", "apm"), cwd=project, env=world.env)
    assert install.returncode == 0, install.stdout + install.stderr
    before = _rows(project)
    released = _publish(world, "lint", "1.1.0")

    trace = tmp_path / "e2-lint.trace"
    update = world.runner.run(
        ("update", _KEYS["lint"], "--yes"),
        cwd=project,
        env={**world.env, "GIT_TRACE": str(trace)},
    )
    assert update.returncode == 0, update.stdout + update.stderr
    rows = _rows(project)
    assert rows[_LINT_PATH]["resolved_commit"] == released.sha
    assert rows[_REVIEW_PATH] == before[_REVIEW_PATH]
    assert _ls_remotes(trace, "skills") == 0, trace.read_text(encoding="utf-8")
