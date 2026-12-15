"""Two marketplace declarations for one Git source are refused at install (#6406).

``apm.lock.yaml`` keeps one marketplace label per Git source, so a project
that declares ``review@acme`` and ``review@mirror`` for the same source could
install and then never update. ``apm install`` refuses that ``apm.yml`` before
any write, naming both declarations and the shared source; a project already
in that state gets the same guidance from ``apm update``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_HOST = "git.example.invalid"
_REMOTE = f"https://{_HOST}/acme/skills"
_NAME = "review"
_SOURCE = f"{_HOST}/acme/skills/packages/review"
_INSTALL = ("install", "--parallel-downloads", "0")
_NAMED = (
    f"review@acme and review@mirror resolve to the same Git source {_SOURCE}",
    "Keep one of them in apm.yml",
)


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        env = isolated.subprocess_env()
        repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
        repository = repositories.create("skills")
        for subdir in ("packages/review", "packages/other"):
            skill = repository.worktree / subdir / "skills" / _NAME / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {_NAME}\ndescription: {subdir}\n---\nbody\n")
            dump_yaml({"name": _NAME, "version": "1.0.0"}, repository.worktree / subdir / "apm.yml")
        commit = repositories.commit(repository, message="publish")
        repositories.tag(repository, "review-v1.0.0", commit)
        self.env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
        self.work = isolated.work_root
        self.root = (
            LocalPackageFactory(isolated.work_root)
            .create("consumer", dependencies=(), targets=("copilot",))
            .root
        )
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)

    def catalog(self, name: str, subdir: str) -> None:
        """Register a local catalog *name* listing ``review`` from *subdir*."""
        folder = self.work / f"catalog-{name}"
        folder.mkdir()
        plugin = {
            "name": _NAME,
            "source": {
                "source": "git-subdir",
                "url": _REMOTE,
                "path": subdir,
                "tag_pattern": "review-v{version}",
            },
        }
        (folder / "marketplace.json").write_text(
            json.dumps({"name": name, "plugins": [plugin]}), encoding="utf-8"
        )
        self.run("marketplace", "add", str(folder), "--name", name, expected=0)

    def declare(self, *catalogs: str, name: str = _NAME) -> None:
        manifest = load_yaml(self.root / "apm.yml")
        manifest.setdefault("dependencies", {})["apm"] = [
            {"name": name if index == 0 else _NAME, "marketplace": catalog, "version": "^1.0.0"}
            for index, catalog in enumerate(catalogs)
        ]
        dump_yaml(manifest, self.root / "apm.yml")

    def run(self, *args: str, expected: int) -> CommandResult:
        result = self.runner.run(
            args, scenario_id="duplicate-marketplace-source", cwd=self.root, env=self.env
        )
        assert result.returncode == expected, f"{result.command!r}\n{result.stdout}{result.stderr}"
        return result

    def state(self) -> tuple:
        snapshot = LifecycleStateSnapshot.capture(self.root, targets=("copilot",))
        files = sorted(
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.is_file() and ".git" not in path.parts
        )
        return snapshot.manifest_bytes, snapshot.lockfile_bytes, snapshot.files, files


def _one_line(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_install_refuses_two_declarations_for_one_source_before_any_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme", "mirror")
    before = world.state()

    result = world.run(*_INSTALL, expected=1)

    output = _one_line(result)
    assert result.returncode == 1
    for part in _NAMED:
        assert part in output, output
    assert world.state() == before
    assert not (world.root / "apm.lock.yaml").exists()


def test_update_names_the_shared_source_for_a_project_already_stuck(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme")
    world.run(*_INSTALL, expected=0)
    # The second declaration for the same source an earlier apm let in.
    world.declare("acme", "mirror")
    before = world.state()

    for args in (("update", "--yes"), ("update", "--dry-run")):
        result = world.run(*args, expected=1)
        output = _one_line(result)
        assert result.returncode == 1
        for part in _NAMED:
            assert part in output, output
        assert "without its marketplace provenance" not in output, output
    assert world.state() == before


def test_update_names_the_shared_source_when_apm_yml_recases_the_locked_declaration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Marketplace and package names compare case-insensitively (#6406)."""
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/review")
    world.declare("acme")
    world.run(*_INSTALL, expected=0)
    world.declare("ACME", "mirror", name="Review")
    before = world.state()

    result = world.run("update", "--yes", expected=1)

    output = _one_line(result)
    assert result.returncode == 1
    for part in _NAMED:
        assert part in output, output
    assert "without its marketplace provenance" not in output, output
    assert world.state() == before


def test_two_catalogs_on_different_sources_install_and_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.catalog("acme", "packages/review")
    world.catalog("mirror", "packages/other")
    world.declare("acme", "mirror")

    installed = world.run(*_INSTALL, expected=0)
    updated = world.run("update", "--yes", expected=0)

    assert installed.returncode == 0
    assert updated.returncode == 0
    lock = load_yaml(world.root / "apm.lock.yaml")
    assert sorted(dep["discovered_via"] for dep in lock["dependencies"]) == ["acme", "mirror"]
