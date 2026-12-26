"""A no-work frozen user install leaves the home tree unchanged.

PROMISE: filesystem.open_world_observation
CELL: OP=install-frozen|install SCOPE=user|project NET=offline
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-filesystem.open_world_observation"),
]


def test_frozen_user_install_leaves_home_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apm_binary_path: Path
) -> None:
    home = tmp_path / "home"
    workspace = home / ".apm"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(workspace))
    monkeypatch.setenv("APM_NO_CACHE", "1")
    monkeypatch.setenv("APM_E2E_TESTS", "1")
    monkeypatch.setenv("COPILOT_HOME", str(home / ".copilot"))
    # Harness and deployment-lock roots are outside this regression.
    (home / ".copilot").mkdir()
    (home / ".apm-local").mkdir()
    monkeypatch.chdir(tmp_path)
    (workspace / "apm.yml").write_text("name: empty\nversion: 1.0.0\n", encoding="utf-8")
    LockFile().write(workspace / "apm.lock.yaml")

    locks = {workspace / ".apm-lifecycle.lock", home / ".apm-local/.apm-lifecycle.lock"}

    def snapshot() -> dict[Path, bytes | None]:
        return {
            path.relative_to(home): None if path.is_dir() else path.read_bytes()
            for path in home.rglob("*")
            if path not in locks
        }

    before = snapshot()
    result = subprocess.run(
        [str(apm_binary_path), "install", "-g", "--frozen"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    after = snapshot()
    assert after == before, sorted(str(p) for p in after.keys() - before.keys())

    compiled = subprocess.run(
        [str(apm_binary_path), "compile", "--global"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    assert not (workspace / "apm_modules").exists()


@pytest.mark.parametrize("user_scope", [True, False], ids=["user", "project"])
def test_package_write_creates_modules_directory(tmp_path, apm_binary_path, user_scope):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=os.environ)
    project = isolated.work_root / "project"
    project.mkdir()
    workspace = isolated.home / ".apm" if user_scope else project
    workspace.mkdir(exist_ok=True)
    env = isolated.subprocess_env()
    env["APM_HOME"] = str(isolated.home / ".apm")

    dependency = tmp_path / "fixture-package"
    skill = dependency / ".apm/skills/scope-test/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: scope-test\ndescription: Scope fixture\n---\nScope fixture\n",
        encoding="utf-8",
    )
    (dependency / "apm.yml").write_text("name: fixture-package\nversion: 1.0.0\n", encoding="utf-8")
    (workspace / "apm.yml").write_text(
        json.dumps(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["copilot"],
                "dependencies": {"apm": [dependency.as_posix()]},
            }
        ),
        encoding="utf-8",
    )
    modules = workspace / "apm_modules"
    assert not modules.exists()
    command = [str(apm_binary_path), "install"]
    if user_scope:
        command.append("-g")
    result = subprocess.run(
        command, cwd=project, env=env, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(modules.rglob("apm.yml"))
