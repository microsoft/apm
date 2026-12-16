"""``apm update -g`` keeps the previous user-scope manifest and lockfile (#6330).

A project rolls back through git: check out the earlier ``apm.yml`` and
``apm.lock.yaml``, then reinstall. The user-scope manifest and lockfile under
``~/.apm`` are usually not in git, so an update that changes the user lockfile
keeps the previous pair under ``~/.apm/previous/``. Restoring that pair and
reinstalling from the cache brings back the earlier deployed bytes.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_evidence import expect_output_violation
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.previous_user_state_kept"),
]

_URL = "https://github.com/test/user-dep.git"
_TARGETS = ("--target", "claude")
_V1 = "---\napplyTo: '**'\n---\n# Dep v1\n"
_V2 = "---\napplyTo: '**'\n---\n# Dep v2\n"
_KEPT = ("apm.yml", "apm.lock.yaml")


@dataclass(frozen=True)
class _Scene:
    isolated: IsolatedApmEnvironment
    runner: ApmLifecycleRunner
    env: dict[str, str]

    def ok(self, *args: str) -> CommandResult:
        result = self.runner.run(
            args, scenario_id="-".join(args[:2]), cwd=self.isolated.work_root, env=self.env
        )
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        return result


def _scene(tmp_path: Path, apm_binary_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "scene", base_env=os.environ)
    env = isolated.subprocess_env(overrides={"PYTHONDONTWRITEBYTECODE": "1"})
    packages = LocalPackageFactory(isolated.package_root)
    source = packages.create("user-dep")
    instruction = packages.add_instruction(source, "user-dep", _V1)
    repositories = LocalGitRepositoryFactory(isolated.package_root, env=env)
    remote = repositories.create("user-dep-remote", source_tree=source.root)
    repositories.commit(remote, message="Publish user-dep v1")
    env = repositories.url_rewrite_subprocess_env(remote, _URL)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for variable in ("COPILOT_HOME", "CLAUDE_CONFIG_DIR"):
        env.pop(variable, None)
    scene = _Scene(isolated, ApmLifecycleRunner((str(apm_binary_path),)), env)
    return scene, repositories, remote, remote.worktree / instruction.relative_to(source.root)


def _install_declared(scene: _Scene) -> None:
    """Declare the git package in the user apm.yml, then ``install -g`` it (no network probe)."""
    manifest = {
        "name": "user",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [_URL]},
    }
    dump_yaml(manifest, scene.isolated.config_root / "apm.yml")
    scene.ok("install", "--global", "--no-policy", *_TARGETS)


def _deployed(home: Path) -> dict[Path, bytes]:
    return {
        path: path.read_bytes()
        for path in sorted(home.rglob("user-dep*.md"))
        if path.is_file() and "apm_modules" not in path.parts and "previous" not in path.parts
    }


def test_update_g_keeps_the_previous_user_manifest_and_lock_for_a_rollback(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scene, repositories, remote, published = _scene(tmp_path, apm_binary_path)
    user_root = scene.isolated.config_root
    home = scene.isolated.home
    _install_declared(scene)
    before = {name: (user_root / name).read_bytes() for name in _KEPT}
    deployed_v1 = _deployed(home)
    assert deployed_v1 and all(b"# Dep v1" in data for data in deployed_v1.values())

    published.write_text(_V2, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v2")
    scene.ok("update", "--global", "--yes", *_TARGETS)
    assert (user_root / "apm.lock.yaml").read_bytes() != before["apm.lock.yaml"]
    assert all(b"# Dep v2" in data for data in _deployed(home).values())

    # The earlier pair is kept beside the user-scope state (#6330).
    kept = user_root / "previous"
    assert {name: (kept / name).read_bytes() for name in _KEPT if (kept / name).is_file()} == (
        before
    )

    # Rollback: restore the kept pair, reinstall offline (the origin is gone) from the cache.
    shutil.rmtree(remote.origin)
    for name in _KEPT:
        shutil.copyfile(kept / name, user_root / name)
    scene.ok("install", "--global", "--no-policy", *_TARGETS)
    assert _deployed(home) == deployed_v1


def _run(scene: _Scene, *args: str, cwd: Path | None = None) -> CommandResult:
    return scene.runner.run(
        args, scenario_id="-".join(args[:2]), cwd=cwd or scene.isolated.work_root, env=scene.env
    )


def _kept(user_root: Path) -> dict[str, bytes]:
    kept = user_root / "previous"
    return {name: (kept / name).read_bytes() for name in _KEPT if (kept / name).is_file()}


def test_failed_and_unchanged_runs_leave_the_kept_pair_and_a_second_change_replaces_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scene, repositories, remote, published = _scene(tmp_path, apm_binary_path)
    user_root = scene.isolated.config_root
    _install_declared(scene)
    assert _kept(user_root) == {}  # a first install has no earlier lockfile to keep
    published.write_text(_V2, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v2")
    scene.ok("update", "--global", "--yes", *_TARGETS)
    first = _kept(user_root)
    assert set(first) == set(_KEPT)

    scene.ok("update", "--global", "--yes", *_TARGETS)  # unchanged: nothing to keep
    assert _kept(user_root) == first
    failed = _run(scene, "install", "--global", "--no-policy", "test/no-such-package", *_TARGETS)
    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert _kept(user_root) == first

    current = {name: (user_root / name).read_bytes() for name in _KEPT}
    published.write_text(_V1, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v3")
    scene.ok("update", "--global", "--yes", *_TARGETS)
    assert _kept(user_root) == current  # one generation: the pair before this change


def test_uninstall_g_keeps_the_pair_and_a_project_install_never_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scene, _, _, _ = _scene(tmp_path, apm_binary_path)
    user_root = scene.isolated.config_root
    _install_declared(scene)
    installed = {name: (user_root / name).read_bytes() for name in _KEPT}

    project = LocalPackageFactory(scene.isolated.work_root).create("consumer", targets=("claude",))
    project_manifest = {
        "name": "consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [_URL]},
    }
    dump_yaml(project_manifest, project.root / "apm.yml")
    added = _run(scene, "install", "--no-policy", cwd=project.root)
    assert added.returncode == 0, added.stdout + added.stderr
    assert (project.root / "apm.lock.yaml").is_file()
    assert _kept(user_root) == {}
    assert not (project.root / "previous").exists()

    scene.ok("uninstall", "--global", "test/user-dep")
    assert _kept(user_root) == installed


def test_a_crash_while_keeping_the_pair_leaves_the_previous_generation_whole(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The new pair is staged (manifest first, lock last) and swapped in whole."""
    scene, repositories, remote, published = _scene(tmp_path, apm_binary_path)
    user_root = scene.isolated.config_root
    _install_declared(scene)
    published.write_text(_V2, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v2")
    scene.ok("update", "--global", "--yes", *_TARGETS)
    first = _kept(user_root)
    assert set(first) == set(_KEPT)

    published.write_text(_V1, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v3")
    with expect_output_violation("I8", reason="the process is killed while keeping the pair"):
        crashed = scene.runner.run(
            ("update", "--global", "--yes", *_TARGETS),
            scenario_id="update-crash",
            cwd=scene.isolated.work_root,
            env={**scene.env, "APM_TEST_PREVIOUS_STATE": "kill-after-manifest"},
        )

    assert crashed.returncode == 137, crashed.stdout + crashed.stderr
    assert _kept(user_root) == first
    # The next changing -g run tidies the unfinished staging pair and keeps its own pair.
    current = {name: (user_root / name).read_bytes() for name in _KEPT}
    published.write_text(_V2, encoding="utf-8")
    repositories.commit(remote, message="Publish user-dep v4")
    scene.ok("update", "--global", "--yes", *_TARGETS)
    assert not (user_root / ".previous.staging").exists()
    assert _kept(user_root) == current


def test_install_g_of_a_second_package_keeps_the_pair_from_before_the_manifest_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``install -g <pkg>`` edits apm.yml before it writes the lock: the kept pair predates both."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scene", base_env=os.environ)
    env = isolated.subprocess_env(overrides={"PYTHONDONTWRITEBYTECODE": "1"})
    for variable in ("COPILOT_HOME", "CLAUDE_CONFIG_DIR"):
        env.pop(variable, None)
    packages = LocalPackageFactory(isolated.package_root)
    sources = []
    for name in ("user-dep", "user-dep-b"):
        source = packages.create(name)
        packages.add_instruction(source, name, f"---\napplyTo: '**'\n---\n# {name}\n")
        sources.append(source.root)
    scene = _Scene(isolated, ApmLifecycleRunner((str(apm_binary_path),)), env)
    user_root, home = isolated.config_root, isolated.home
    scene.ok("install", "--global", "--no-policy", str(sources[0]), *_TARGETS)
    only_a = {name: (user_root / name).read_bytes() for name in _KEPT}
    deployed_a = _deployed(home)

    scene.ok("install", "--global", "--no-policy", str(sources[1]), *_TARGETS)
    assert _kept(user_root) == only_a
    assert b"user-dep-b" not in _kept(user_root)["apm.yml"]

    shutil.rmtree(sources[1])  # the restored pair needs nothing of B
    for name in _KEPT:
        shutil.copyfile(user_root / "previous" / name, user_root / name)
    scene.ok("install", "--global", "--no-policy", *_TARGETS)
    assert _deployed(home) == deployed_a
