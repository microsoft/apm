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

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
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
    scene.ok("install", "--global", "--no-policy", _URL, *_TARGETS)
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

    # Rollback: restore the kept pair, reinstall offline from the cache.
    for name in _KEPT:
        shutil.copyfile(kept / name, user_root / name)
    scene.ok("install", "--global", "--no-policy", *_TARGETS)
    assert _deployed(home) == deployed_v1
