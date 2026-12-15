"""Real-binary contracts: transitive resolution reads the manifest this run installs.

The resolver must read each package's ``apm.yml`` from the content the current
command materializes, not from the copy a previous install left in
``apm_modules``. Otherwise a local package that adds or drops a dependency, or a
branch-pinned parent whose new commit re-pins a child, only converges on the
next run (#3401, folding in #3392 and #3501).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
]

_INSTALL = ("install", "--target", "copilot", "--no-policy", "--parallel-downloads", "0")
_UPDATE = ("update", "--yes", "--target", "copilot", "--parallel-downloads", "0")
_PARENT_URL = "https://gitlab.example.invalid/acme/pack.git"
_CHILD_URL = "https://gitlab.example.invalid/acme/child.git"


def _skill(name: str, marker: str) -> str:
    return f"---\nname: {name}\ndescription: Resolution contract skill {name}\n---\n# {marker}\n"


def _runner(apm_binary_path: Path) -> ApmLifecycleRunner:
    return ApmLifecycleRunner(
        (str(apm_binary_path),),
        timeout_seconds=120,
        scenario_timeout_seconds=300,
    )


def _set_dependencies(package: LocalPackage, dependencies: list[object]) -> None:
    manifest = load_yaml(package.manifest_path)
    if dependencies:
        manifest["dependencies"] = {"apm": dependencies}
    else:
        manifest.pop("dependencies", None)
    dump_yaml(manifest, package.manifest_path)


def _locked_keys(lock_path: Path) -> dict[str, object]:
    lock = load_yaml(lock_path)
    return {dep["repo_url"]: dep for dep in lock.get("dependencies", [])}


def _local_packages(root: Path) -> tuple[IsolatedApmEnvironment, LocalPackage, LocalPackage]:
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    factory = LocalPackageFactory(isolated.package_root)
    child = factory.create("pkg-b")
    factory.add_skill(child, "pkg-b", _skill("pkg-b", "pkg-b"))
    parent = factory.create("pkg-a")
    factory.add_skill(parent, "pkg-a", _skill("pkg-a", "pkg-a"))
    return isolated, parent, child


def test_local_package_that_drops_a_dependency_removes_it_in_one_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#3401: lock, dependency tree and deployed files lose the dropped child at once."""
    isolated, parent, _child = _local_packages(tmp_path / "drop")
    env = isolated.subprocess_env()
    _set_dependencies(parent, ["../pkg-b"])
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=(os.path.relpath(parent.root, isolated.work_root / "project"),),
        targets=("copilot",),
    )
    runner = _runner(apm_binary_path)

    first = runner.run(_INSTALL, scenario_id="drop-first", cwd=project.root, env=env)
    assert first.returncode == 0, first.stderr
    assert set(_locked_keys(project.root / "apm.lock.yaml")) == {"_local/pkg-a", "_local/pkg-b"}
    assert (project.root / ".agents/skills/pkg-b/SKILL.md").is_file()

    _set_dependencies(parent, [])
    second = runner.run(_INSTALL, scenario_id="drop-second", cwd=project.root, env=env)
    assert second.returncode == 0, second.stderr

    assert set(_locked_keys(project.root / "apm.lock.yaml")) == {"_local/pkg-a"}
    assert not (project.root / ".agents/skills/pkg-b").exists()
    assert (project.root / ".agents/skills/pkg-a/SKILL.md").is_file()
    tree = runner.run(("deps", "tree"), scenario_id="drop-tree", cwd=project.root, env=env)
    assert tree.returncode == 0, tree.stderr
    assert "pkg-a" in tree.stdout
    assert "pkg-b" not in tree.stdout


def test_local_sources_sharing_one_slot_reuse_this_runs_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two local packages in same-named directories share one ``_local/`` slot.

    Now that every local source is rechecked, the second one reaches the slot
    after the first already staged it this run. It must reuse that copy, as
    before, instead of failing to stage the slot twice, on cold and warm runs.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "shared", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for group, name in (("a", "shared-one"), ("b", "shared-two")):
        sources = LocalPackageFactory(isolated.package_root / group)
        package = sources.create("shared")
        sources.add_skill(package, name, _skill(name, name))
        manifest = load_yaml(package.manifest_path)
        manifest["name"] = name
        dump_yaml(manifest, package.manifest_path)
    project_root = isolated.work_root / "project"
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=tuple(
            os.path.relpath(isolated.package_root / group / "shared", project_root)
            for group in ("a", "b")
        ),
        targets=("copilot",),
    )
    runner = _runner(apm_binary_path)

    for scenario in ("shared-cold", "shared-warm"):
        result = runner.run(_INSTALL, scenario_id=scenario, cwd=project.root, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "already staged" not in result.stdout + result.stderr
        lock = load_yaml(project.root / "apm.lock.yaml")
        assert sorted(dep["local_path"] for dep in lock["dependencies"]) == [
            "../../packages/a/shared",
            "../../packages/b/shared",
        ]


@pytest.mark.parametrize("scope", ["project", "user"])
def test_local_package_that_adds_a_dependency_installs_it_in_one_install(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#3501: the new child arrives with the install that sees the edited manifest."""
    isolated, parent, child = _local_packages(tmp_path / scope)
    env = isolated.subprocess_env()
    runner = _runner(apm_binary_path)
    if scope == "user":
        # Relative transitive paths at user scope are out of scope (#2815).
        child_entry = str(child.root)
        cwd = isolated.work_root
        first_args = ("install", "-g", str(parent.root), *_INSTALL[1:])
        again_args = ("install", "-g", *_INSTALL[1:])
        apm_dir = isolated.home / ".apm"
        deployed = isolated.home / ".agents/skills"
    else:
        child_entry = "../pkg-b"
        cwd = (
            LocalPackageFactory(isolated.work_root)
            .create(
                "project",
                dependencies=(os.path.relpath(parent.root, isolated.work_root / "project"),),
                targets=("copilot",),
            )
            .root
        )
        first_args = again_args = _INSTALL
        apm_dir = cwd
        deployed = cwd / ".agents/skills"

    first = runner.run(first_args, scenario_id=f"add-first-{scope}", cwd=cwd, env=env)
    assert first.returncode == 0, first.stderr
    assert set(_locked_keys(apm_dir / "apm.lock.yaml")) == {"_local/pkg-a"}

    _set_dependencies(parent, [child_entry])
    second = runner.run(again_args, scenario_id=f"add-second-{scope}", cwd=cwd, env=env)
    assert second.returncode == 0, second.stderr

    locked = _locked_keys(apm_dir / "apm.lock.yaml")
    assert set(locked) == {"_local/pkg-a", "_local/pkg-b"}
    assert locked["_local/pkg-b"]["resolved_by"] == "_local/pkg-a"
    assert (deployed / "pkg-b/SKILL.md").is_file()


def test_unchanged_local_reinstall_is_byte_identical(tmp_path: Path, apm_binary_path: Path) -> None:
    """Rechecking local sources must not churn the lock or deployed files."""
    isolated, parent, _child = _local_packages(tmp_path / "unchanged")
    env = isolated.subprocess_env()
    _set_dependencies(parent, ["../pkg-b"])
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=(os.path.relpath(parent.root, isolated.work_root / "project"),),
        targets=("copilot",),
    )
    runner = _runner(apm_binary_path)
    first = runner.run(_INSTALL, scenario_id="unchanged-first", cwd=project.root, env=env)
    assert first.returncode == 0, first.stderr
    before = ArtifactSnapshot.capture(project.root)

    again = runner.run(_INSTALL, scenario_id="unchanged-again", cwd=project.root, env=env)
    assert again.returncode == 0, again.stderr
    assert_unchanged(before, ArtifactSnapshot.capture(project.root))


def test_update_resolves_the_child_pinned_by_a_branch_parent_new_commit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#3392: one ``apm update`` reads the parent's new commit and locks its child pin."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "update", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    sources = LocalPackageFactory(isolated.package_root)

    child_source = sources.create("child")
    sources.add_skill(child_source, "child", _skill("child", "child version one"))
    child = repositories.create("child", source_tree=child_source.root)
    child_a = repositories.commit(child, message="child version one")
    (child.worktree / "skills" / "child" / "SKILL.md").write_text(
        _skill("child", "child version two"), encoding="utf-8"
    )
    child_b = repositories.commit(child, message="child version two")

    parent_source = sources.create(
        "pack",
        dependencies=({"git": _CHILD_URL, "type": "gitlab", "ref": child_a.sha},),
    )
    sources.add_skill(parent_source, "pack", _skill("pack", "pack"))
    parent = repositories.create("pack", source_tree=parent_source.root)
    repositories.commit(parent, message="pin child A")

    env = repositories.url_rewrite_subprocess_env_many(((parent, _PARENT_URL), (child, _CHILD_URL)))
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=({"git": _PARENT_URL, "type": "gitlab", "ref": "main"},),
        targets=("copilot",),
    )
    runner = _runner(apm_binary_path)
    deployed_child = project.root / ".agents/skills/child/SKILL.md"

    first = runner.run(_INSTALL, scenario_id="update-first", cwd=project.root, env=env)
    assert first.returncode == 0, first.stderr
    child_key = "acme/child"
    assert _locked_keys(project.root / "apm.lock.yaml")[child_key]["resolved_commit"] == child_a.sha
    assert "child version one" in deployed_child.read_text(encoding="utf-8")

    parent_manifest = load_yaml(parent.worktree / "apm.yml")
    parent_manifest["dependencies"]["apm"][0]["ref"] = child_b.sha
    dump_yaml(parent_manifest, parent.worktree / "apm.yml")
    parent_b = repositories.commit(parent, message="pin child B")

    updated = runner.run(_UPDATE, scenario_id="update-repin", cwd=project.root, env=env)
    assert updated.returncode == 0, updated.stderr
    locked = _locked_keys(project.root / "apm.lock.yaml")
    assert locked["acme/pack"]["resolved_commit"] == parent_b.sha
    assert locked[child_key]["resolved_commit"] == child_b.sha
    assert "child version two" in deployed_child.read_text(encoding="utf-8")

    after_update = ArtifactSnapshot.capture(project.root)
    converged = runner.run(_UPDATE, scenario_id="update-converged", cwd=project.root, env=env)
    assert converged.returncode == 0, converged.stderr
    assert_unchanged(after_update, ArtifactSnapshot.capture(project.root))
    replay = runner.run(_INSTALL, scenario_id="update-replay", cwd=project.root, env=env)
    assert replay.returncode == 0, replay.stderr
    assert_unchanged(after_update, ArtifactSnapshot.capture(project.root))


_PACKS_URL = "https://gitlab.example.invalid/acme/packs.git"
_DEMO = "packs/demo"


def _skill_package(tree: Path, name: str) -> None:
    """Write ``skills/<name>`` as an APM package holding one skill."""
    folder = tree / "skills" / name
    folder.mkdir(parents=True)
    dump_yaml({"name": name, "version": "1.0.0"}, folder / "apm.yml")
    (folder / "SKILL.md").write_text(_skill(name, name), encoding="utf-8")


def _set_demo_children(repository, children: list[str]):
    """Point ``packs/demo/apm.yml`` at ``skills/<child>`` for each child."""
    path = repository.worktree / _DEMO / "apm.yml"
    manifest = load_yaml(path)
    manifest["dependencies"] = {"apm": [f"../../skills/{child}" for child in children]}
    dump_yaml(manifest, path)


def _virtual_pack_repository(tmp_path: Path, apm_binary_path: Path):
    """One repository: skill packages ``one`` and ``two``, and ``packs/demo`` listing both.

    The project depends on ``packs/demo`` only, as a virtual subdirectory package
    on the repository's default branch.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "virtual", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    source = isolated.package_root / "packs-source"
    for name in ("one", "two"):
        _skill_package(source, name)
    (source / _DEMO).mkdir(parents=True)
    dump_yaml({"name": "demo", "version": "1.0.0"}, source / _DEMO / "apm.yml")
    repository = repositories.create("packs", source_tree=source)
    _set_demo_children(repository, ["one", "two"])
    repositories.commit(repository, message="demo lists one and two")
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=({"git": _PACKS_URL, "path": _DEMO, "type": "gitlab"},),
        targets=("copilot",),
    )
    env = repositories.url_rewrite_subprocess_env_many(((repository, _PACKS_URL),))
    return repositories, repository, project, env, _runner(apm_binary_path)


def _virtual_pack_commits(lock_path: Path) -> dict[str, object]:
    return {
        dep.get("virtual_path"): dep.get("resolved_commit")
        for dep in load_yaml(lock_path).get("dependencies", [])
        if dep["repo_url"] == "acme/packs"
    }


def _converged_runs(
    runner: ApmLifecycleRunner, project: LocalPackage, env: dict[str, str], scenario: str
) -> list[tuple[str, int, bool, str]]:
    """Re-run update (I2), then ``install --frozen`` and ``audit --ci`` (I3).

    Returns each command's exit code, whether the project bytes changed, and
    its output.
    """
    outcomes = []
    for suffix, argv in (
        ("again", _UPDATE),
        ("frozen", ("install", "--frozen", "--target", "copilot", "--no-policy")),
        ("audit", ("audit", "--ci")),
    ):
        before = ArtifactSnapshot.capture(project.root)
        result = runner.run(argv, scenario_id=f"{scenario}-{suffix}", cwd=project.root, env=env)
        changed = before != ArtifactSnapshot.capture(project.root)
        outcomes.append((suffix, result.returncode, changed, result.stdout + result.stderr))
    return outcomes


def test_update_installs_child_added_by_a_virtual_package_in_one_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5895 (a): one update installs a child the virtual package's new commit adds."""
    repositories, repository, project, env, runner = _virtual_pack_repository(
        tmp_path, apm_binary_path
    )
    installed = runner.run(_INSTALL, scenario_id="virtual-add-first", cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert not (project.root / ".agents/skills/three").exists()

    _skill_package(repository.worktree, "three")
    _set_demo_children(repository, ["one", "two", "three"])
    added = repositories.commit(repository, message="demo also lists three")

    updated = runner.run(_UPDATE, scenario_id="virtual-add-update", cwd=project.root, env=env)

    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert (project.root / ".agents/skills/three/SKILL.md").is_file()
    # The parent and every child it lists lock the commit this update read.
    assert _virtual_pack_commits(project.root / "apm.lock.yaml") == {
        "packs/demo": added.sha,
        "skills/one": added.sha,
        "skills/two": added.sha,
        "skills/three": added.sha,
    }
    # Converged: update again, --frozen and audit --ci all pass and write nothing.
    for step, returncode, changed, output in _converged_runs(runner, project, env, "virtual-add"):
        assert (step, returncode, changed) == (step, 0, False), output


def test_update_removes_child_dropped_by_a_virtual_package_in_one_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5895 (b): one update removes a child the new commit drops and whose folder it deleted."""
    repositories, repository, project, env, runner = _virtual_pack_repository(
        tmp_path, apm_binary_path
    )
    installed = runner.run(_INSTALL, scenario_id="virtual-drop-first", cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (project.root / ".agents/skills/two/SKILL.md").is_file()

    shutil.rmtree(repository.worktree / "skills" / "two")
    _set_demo_children(repository, ["one"])
    dropped = repositories.commit(repository, message="demo drops two and deletes its folder")

    updated = runner.run(_UPDATE, scenario_id="virtual-drop-update", cwd=project.root, env=env)

    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert not (project.root / ".agents/skills/two").exists()
    assert (project.root / ".agents/skills/one/SKILL.md").is_file()
    assert _virtual_pack_commits(project.root / "apm.lock.yaml") == {
        "packs/demo": dropped.sha,
        "skills/one": dropped.sha,
    }
    for step, returncode, changed, output in _converged_runs(runner, project, env, "virtual-drop"):
        assert (step, returncode, changed) == (step, 0, False), output


def test_update_installs_grandchild_added_under_a_nested_virtual_package_in_one_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5895: a same-repo child re-pinned to the new commit re-reads its own manifest."""
    repositories, repository, project, env, runner = _virtual_pack_repository(
        tmp_path, apm_binary_path
    )
    inner = repository.worktree / "packs" / "inner"
    inner.mkdir(parents=True)
    dump_yaml(
        {"name": "inner", "version": "1.0.0", "dependencies": {"apm": ["../../skills/two"]}},
        inner / "apm.yml",
    )
    demo_manifest = repository.worktree / "packs" / "demo" / "apm.yml"
    demo = load_yaml(demo_manifest)
    demo["dependencies"]["apm"] = ["../../skills/one", "../inner"]
    dump_yaml(demo, demo_manifest)
    repositories.commit(repository, message="nest two under inner")
    first = runner.run(_INSTALL, scenario_id="nested-first", cwd=project.root, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert (project.root / ".agents/skills/two/SKILL.md").is_file()

    three = repository.worktree / "skills" / "three"
    three.mkdir(parents=True)
    (three / "apm.yml").write_text("name: three\nversion: 1.0.0\n", encoding="utf-8")
    (three / "SKILL.md").write_text(_skill("three", "three"), encoding="utf-8")
    inner_manifest = load_yaml(inner / "apm.yml")
    inner_manifest["dependencies"]["apm"].append("../../skills/three")
    dump_yaml(inner_manifest, inner / "apm.yml")
    added = repositories.commit(repository, message="inner adds three")

    updated = runner.run(_UPDATE, scenario_id="nested-update", cwd=project.root, env=env)
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert (project.root / ".agents/skills/three/SKILL.md").is_file()
    assert _virtual_pack_commits(project.root / "apm.lock.yaml") == {
        "packs/demo": added.sha,
        "packs/inner": added.sha,
        "skills/one": added.sha,
        "skills/two": added.sha,
        "skills/three": added.sha,
    }
    for step, returncode, changed, output in _converged_runs(runner, project, env, "nested"):
        assert (step, returncode, changed) == (step, 0, False), output


_SOLO_URL = "https://gitlab.example.invalid/acme/solo.git"


def _pack_rows(lock_path: Path) -> dict[str, object]:
    lock = load_yaml(lock_path)
    return {
        f"{dep['repo_url']}/{dep.get('virtual_path') or ''}": dep.get("resolved_commit")
        for dep in lock.get("dependencies", [])
        if dep["repo_url"] == "acme/packs"
    }


def test_targeted_update_keeps_an_unselected_virtual_package_and_its_children(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5895: refetching virtual packages during an update stays within the selection."""
    repositories, repository, project, env, runner = _virtual_pack_repository(
        tmp_path, apm_binary_path
    )
    solo_tree = tmp_path / "solo-tree"
    (solo_tree / "skills" / "solo").mkdir(parents=True)
    (solo_tree / "apm.yml").write_text("name: solo\nversion: 1.0.0\n", encoding="utf-8")
    solo_skill = solo_tree / "skills" / "solo" / "SKILL.md"
    solo_skill.write_text(_skill("solo", "solo version one"), encoding="utf-8")
    solo = repositories.create("solo", source_tree=solo_tree)
    repositories.commit(solo, message="solo one")
    env = repositories.url_rewrite_subprocess_env_many(
        ((repository, _PACKS_URL), (solo, _SOLO_URL))
    )
    manifest = load_yaml(project.manifest_path)
    manifest["dependencies"]["apm"].append({"git": _SOLO_URL, "type": "gitlab", "ref": "main"})
    dump_yaml(manifest, project.manifest_path)

    first = runner.run(_INSTALL, scenario_id="virtual-select-first", cwd=project.root, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    lock_path = project.root / "apm.lock.yaml"
    pack_rows = _pack_rows(lock_path)
    assert len(pack_rows) == 3

    three = repository.worktree / "skills" / "three"
    three.mkdir(parents=True)
    (three / "apm.yml").write_text("name: three\nversion: 1.0.0\n", encoding="utf-8")
    (three / "SKILL.md").write_text(_skill("three", "three"), encoding="utf-8")
    demo_manifest = repository.worktree / "packs" / "demo" / "apm.yml"
    demo = load_yaml(demo_manifest)
    demo["dependencies"]["apm"].append("../../skills/three")
    dump_yaml(demo, demo_manifest)
    repositories.commit(repository, message="add three")
    (solo.worktree / "skills" / "solo" / "SKILL.md").write_text(
        _skill("solo", "solo version two"), encoding="utf-8"
    )
    solo_two = repositories.commit(solo, message="solo two")

    updated = runner.run(
        (*_UPDATE, "acme/solo"), scenario_id="virtual-select-update", cwd=project.root, env=env
    )
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert _locked_keys(lock_path)["acme/solo"]["resolved_commit"] == solo_two.sha
    assert "solo version two" in (project.root / ".agents/skills/solo/SKILL.md").read_text(
        encoding="utf-8"
    )
    assert _pack_rows(lock_path) == pack_rows
    assert not (project.root / ".agents/skills/three").exists()


def _sha_pinned_world(tmp_path: Path, apm_binary_path: Path):
    """A whole-repository package at two commits; the project pins the first by full SHA."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "pinned", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    tree = tmp_path / "solo-tree"
    (tree / "skills" / "solo").mkdir(parents=True)
    (tree / "apm.yml").write_text("name: solo\nversion: 1.0.0\n", encoding="utf-8")
    skill = tree / "skills" / "solo" / "SKILL.md"
    skill.write_text(_skill("solo", "solo at the first pin"), encoding="utf-8")
    solo = repositories.create("solo", source_tree=tree)
    first = repositories.commit(solo, message="solo one")
    (solo.worktree / "skills" / "solo" / "SKILL.md").write_text(
        _skill("solo", "solo at the second pin"), encoding="utf-8"
    )
    second = repositories.commit(solo, message="solo two")
    env = repositories.url_rewrite_subprocess_env_many(((solo, _SOLO_URL),))
    project = LocalPackageFactory(isolated.work_root).create(
        "project",
        dependencies=({"git": _SOLO_URL, "type": "gitlab", "ref": first.sha},),
        targets=("copilot",),
    )
    runner = _runner(apm_binary_path)
    installed = runner.run(_INSTALL, scenario_id="pinned-first", cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert _locked_keys(project.root / "apm.lock.yaml")["acme/solo"]["resolved_commit"] == first.sha
    manifest = load_yaml(project.manifest_path)
    manifest["dependencies"]["apm"][0]["ref"] = second.sha
    dump_yaml(manifest, project.manifest_path)
    return project, env, runner, second, solo.origin


def test_update_moves_a_full_sha_pin_to_the_commit_apm_yml_now_names(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5895 contract: a full-SHA pin that differs from its lock row is re-read on update."""
    project, env, runner, second, _origin = _sha_pinned_world(tmp_path, apm_binary_path)

    updated = runner.run(_UPDATE, scenario_id="pinned-update", cwd=project.root, env=env)
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert (
        _locked_keys(project.root / "apm.lock.yaml")["acme/solo"]["resolved_commit"] == second.sha
    )
    deployed = project.root / ".agents/skills/solo/SKILL.md"
    assert "solo at the second pin" in deployed.read_text(encoding="utf-8")
    for step, returncode, changed, output in _converged_runs(runner, project, env, "pinned"):
        assert (step, returncode, changed) == (step, 0, False), output


@pytest.mark.parametrize(
    ("remedy", "argv"),
    [
        pytest.param(
            "frozen",
            ("install", "--no-frozen", "--target", "copilot", "--no-policy"),
            id="frozen-remedy",
        ),
        pytest.param("audit", _UPDATE, id="audit-remedy"),
    ],
)
def test_frozen_and_audit_refuse_a_full_sha_pin_that_moved_past_its_lock_row(
    tmp_path: Path, apm_binary_path: Path, remedy: str, argv: tuple[str, ...]
) -> None:
    """#5895 contract, I3: before the update, --frozen and audit --ci both refuse.

    Neither re-resolves silently, and the remedy each one prints converges the
    project on the new pin.
    """
    project, env, runner, second, _origin = _sha_pinned_world(tmp_path, apm_binary_path)
    before = ArtifactSnapshot.capture(project.root)

    frozen = runner.run(
        ("install", "--frozen", "--target", "copilot", "--no-policy"),
        scenario_id="pinned-frozen",
        cwd=project.root,
        env=env,
    )
    # Wide enough that audit's table keeps the remedy on one line.
    audit = runner.run(
        ("audit", "--ci"),
        scenario_id="pinned-audit",
        cwd=project.root,
        env={**env, "COLUMNS": "240"},
    )

    assert frozen.returncode == 1, frozen.stdout + frozen.stderr
    assert "apm.lock.yaml is out of sync with apm.yml" in frozen.stdout + frozen.stderr
    assert "Run 'apm install --no-frozen'" in frozen.stdout + frozen.stderr
    assert audit.returncode == 1, audit.stdout + audit.stderr
    assert "1 ref mismatch -- run 'apm update' to update lockfile" in audit.stdout
    assert_unchanged(before, ArtifactSnapshot.capture(project.root))

    fixed = runner.run(argv, scenario_id=f"pinned-{remedy}-remedy", cwd=project.root, env=env)
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert (
        _locked_keys(project.root / "apm.lock.yaml")["acme/solo"]["resolved_commit"] == second.sha
    )
    deployed = project.root / ".agents/skills/solo/SKILL.md"
    assert "solo at the second pin" in deployed.read_text(encoding="utf-8")
    for step, returncode, changed, output in _converged_runs(runner, project, env, remedy):
        assert (step, returncode, changed) == (step, 0, False), output


def test_update_of_an_unreachable_whole_repository_package_keeps_the_update_failure(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Parity with v0.40.2: a whole-repository failure keeps update's own message.

    Only the virtual-subdirectory failures #5895 moved into resolution take
    install's direct-failure message.
    """
    project, env, runner, _second, origin = _sha_pinned_world(tmp_path, apm_binary_path)
    manifest = load_yaml(project.manifest_path)
    manifest["dependencies"]["apm"][0]["ref"] = "main"
    dump_yaml(manifest, project.manifest_path)
    branch = runner.run(_INSTALL, scenario_id="unreachable-branch", cwd=project.root, env=env)
    assert branch.returncode == 0, branch.stdout + branch.stderr
    shutil.rmtree(origin)
    before = ArtifactSnapshot.capture(project.root)

    updated = runner.run(_UPDATE, scenario_id="unreachable-update", cwd=project.root, env=env)

    output = updated.stdout + updated.stderr
    assert updated.returncode == 1, output
    lines = [line.strip() for line in output.splitlines()]
    assert "[x] One or more dependencies failed to resolve; nothing was changed." in lines, output
    assert "failed validation" not in output, output
    assert_unchanged(before, ArtifactSnapshot.capture(project.root))
