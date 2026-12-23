"""A registry dependency's ``path:`` installs only the directory or file it names (#7643).

The registry serves whole packages. The selected part was checked for existence at
best, and every primitive in the package was deployed.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_package_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import (
    BASE,
    REGISTRY_HOST,
    RegistryGateway,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.git_link_fixture import tree_bytes
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import flat_registry_archive
from tests.utils.local_scripted_https_proxy import local_scripted_https_proxy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-single-file-package-materialization"),
    pytest.mark.promise("P-OWN-package-content-hash"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_PACKAGE_FILES = [
    ("apm.yml", "name: tools\nversion: 1.0.0\ndescription: fixture\n"),
    ("LICENSE", "Fixture licence\n"),
    *(
        (f".apm/skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: {name}\n---\n{name}\n")
        for name in ("alpha", "beta")
    ),
    (
        ".apm/instructions/guide.instructions.md",
        "---\napplyTo: '**'\ndescription: guide\n---\n# Guide\n",
    ),
]
_SKILL = ".apm/skills/alpha"
_FILE = ".apm/instructions/guide.instructions.md"
_WHOLE = {"rules/guide.md", "skills/alpha/SKILL.md", "skills/beta/SKILL.md"}


class _World:
    def __init__(self, tmp_path: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "path", base_env=dict(os.environ))
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.gateway = RegistryGateway()
        archive = flat_registry_archive(_PACKAGE_FILES)
        self.gateway.registry.seed("acme/tools", "1.0.0", archive)
        self.policy = self.isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()

    def declare(self, path: str | None) -> None:
        entry = {"id": "acme/tools", "version": "1.0.0"}
        if path is not None:
            entry["path"] = path
        dump_yaml(
            {
                "name": "consumer",
                "version": "0.0.0",
                "targets": ["claude"],
                "registries": {
                    "fixture": {"url": f"https://{REGISTRY_HOST}{BASE}"},
                    "default": "fixture",
                },
                "dependencies": {"apm": [entry]},
            },
            self.project / "apm.yml",
        )

    @contextlib.contextmanager
    def serve(self) -> Iterator[None]:
        with local_scripted_https_proxy(
            self.isolated.root / "tls", {REGISTRY_HOST: self.gateway.handle}
        ) as proxy:
            self.env = proxy.child_environment(self.isolated.subprocess_env())
            self.env["APM_NON_INTERACTIVE"] = "1"
            self.ok("experimental", "enable", "registries")
            yield

    def run(self, *args: str) -> CommandResult:
        result = self.runner.run(args, scenario_id=args[0], cwd=self.project, env=self.env)
        assert (result.stdout + result.stderr).isascii(), result.stdout + result.stderr
        return result

    def ok(self, *args: str) -> str:
        result = self.run(*args)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout + result.stderr

    def install(self, *args: str) -> str:
        return self.ok("install", "--policy", str(self.policy), *args)

    def audit(self) -> None:
        self.ok("audit", "--ci", "--policy", str(self.policy))

    def drop_modules(self) -> None:
        shutil.rmtree(self.project / "apm_modules")

    def deployed(self) -> set[str]:
        root = self.project / ".claude"
        return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}

    def locked(self) -> LockedDependency:
        (row,) = LockFile.read(self.project / "apm.lock.yaml").get_all_dependencies()
        return row


@pytest.mark.parametrize(
    ("path", "expected"),
    [(_SKILL, {"skills/alpha/SKILL.md", "skills/alpha/LICENSE"}), (_FILE, {"rules/guide.md"})],
    ids=["directory", "file"],
)
def test_path_installs_only_the_selection(
    tmp_path: Path, apm_binary_path: Path, path: str, expected: set[str]
) -> None:
    """Install, its repeat, a cold audit, a cold frozen replay and an update agree."""
    world = _World(tmp_path, apm_binary_path)
    world.declare(path)
    with world.serve():
        world.install()
        assert world.deployed() == expected
        assert world.locked().virtual_path == path

        before = tree_bytes(world.project)
        world.install()
        assert tree_bytes(world.project) == before

        world.drop_modules()
        world.audit()
        world.install("--frozen")
        assert tree_bytes(world.project) == before
        world.ok("update", "--yes")
        assert world.deployed() == expected
        assert not (world.project / ".claude" / "skills" / "beta").exists()


@pytest.mark.parametrize("path", [".apm/skills/absent", ".apm/instructions/absent.instructions.md"])
def test_a_path_the_package_does_not_hold_fails(
    tmp_path: Path, apm_binary_path: Path, path: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.declare(path)
    with world.serve():
        before = tree_bytes(world.project)
        result = world.run("install", "--policy", str(world.policy))
        output = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, output
        assert f"virtual sub-path '{path}' not found in package 'acme/tools'" in output
        assert tree_bytes(world.project) == before


@pytest.mark.parametrize("path", [_SKILL, _FILE], ids=["directory", "file"])
def test_a_lock_that_recorded_the_whole_package_replays_until_updated(
    tmp_path: Path, apm_binary_path: Path, path: str
) -> None:
    """APM 1.0.1 locked the whole package's content hash for a ``path:`` dependency."""
    world = _World(tmp_path, apm_binary_path)
    world.declare(path)
    whole = tmp_path / "whole"
    for name, text in _PACKAGE_FILES:
        (whole / name).parent.mkdir(parents=True, exist_ok=True)
        (whole / name).write_text(text, encoding="utf-8")
    with world.serve():
        world.install()
        selected = world.deployed()
        lock_path = world.project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        (row,) = lock["dependencies"]
        row["content_hash"] = compute_package_hash(whole)
        row.pop("carried_licenses", None)
        dump_yaml(lock, lock_path)
        world.drop_modules()

        world.install()
        assert world.deployed() >= _WHOLE
        world.drop_modules()
        world.audit()
        world.install("--frozen")

        preview = world.ok("update", "--dry-run")
        assert "1.0.0 content (" in preview
        assert world.deployed() >= _WHOLE
        world.ok("update", "--yes")
        assert world.deployed() == selected
        assert not (world.project / ".claude" / "skills" / "beta").exists()
        world.audit()


@pytest.mark.parametrize("path", [".apm/instructions", ".apm/instructions/absent.instructions.md"])
def test_an_older_lock_replays_a_path_that_cannot_be_selected(
    tmp_path: Path, apm_binary_path: Path, path: str
) -> None:
    """APM 1.0.1 installed the whole package for these paths; a cold replay still does."""
    world = _World(tmp_path, apm_binary_path)
    world.declare(None)
    with world.serve():
        world.install()
        lock_path = world.project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        (row,) = lock["dependencies"]
        row.update(virtual_path=path, is_virtual=True)
        for record in lock["deployments"]:
            record.update(owners=[f"acme/tools/{path}"], active_owner=f"acme/tools/{path}")
        dump_yaml(lock, lock_path)
        world.declare(path)

        world.drop_modules()
        world.audit()
        world.install("--frozen")
        assert world.deployed() == _WHOLE

        world.drop_modules()
        row["content_hash"] = f"sha256:{'0' * 64}"
        dump_yaml(lock, lock_path)
        result = world.run("install", "--frozen", "--policy", str(world.policy))
        assert result.returncode == 1, result.stdout + result.stderr


def test_a_selection_that_depends_on_its_own_subfolder_replays(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The outer row's hash leaves the nested row's folder out (#7330)."""
    world = _World(tmp_path, apm_binary_path)
    nested = [
        ("apm.yml", "name: nest\nversion: 1.0.0\ndescription: fixture\n"),
        (
            "bundle/apm.yml",
            "name: bundle\nversion: 1.0.0\ndescription: fixture\ndependencies:\n  apm:\n"
            "    - id: acme/nest\n      version: 1.0.0\n      path: bundle/inner\n"
            "      registry: fixture\n",
        ),
        *(
            (f"{folder}/SKILL.md", f"---\nname: {name}\ndescription: {name}\n---\n{name}\n")
            for folder, name in (("bundle/.apm/skills/outer", "outer"), ("bundle/inner", "inner"))
        ),
        (".apm/skills/other/SKILL.md", "---\nname: other\ndescription: other\n---\nother\n"),
    ]
    world.gateway.registry.seed("acme/nest", "1.0.0", flat_registry_archive(nested))
    world.declare(None)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [{"id": "acme/nest", "version": "1.0.0", "path": "bundle"}]
    dump_yaml(manifest, world.project / "apm.yml")
    expected = {"skills/outer/SKILL.md", "skills/inner/SKILL.md"}
    with world.serve():
        world.install()
        assert world.deployed() == expected
        before = tree_bytes(world.project)

        world.drop_modules()
        world.audit()
        world.install("--frozen")
        assert tree_bytes(world.project) == before
        assert "content (" not in world.ok("update", "--dry-run")
        world.ok("update", "--yes")
        assert world.deployed() == expected
        assert not (world.project / ".claude" / "skills" / "other").exists()


def test_control_without_path_the_whole_package_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.declare(None)
    with world.serve():
        world.install()
        assert world.deployed() == _WHOLE
        assert (world.project / ".claude" / "skills" / "beta" / "SKILL.md").is_file()


@pytest.mark.parametrize(
    ("path", "selectable"),
    [(".apm/instructions", False), (_SKILL, True)],
    ids=["loose-files-refused", "control-skill-updates"],
)
def test_update_of_an_older_whole_package_lock_row(
    tmp_path: Path, apm_binary_path: Path, path: str, selectable: bool
) -> None:
    """An older lock row recorded the whole package for a ``path:``. ``apm update``
    narrows a selectable path (rc 0, the lock moves); a folder of loose files is
    neither a skill nor a package, so update exits 1, names the path and leaves
    every file and apm.lock.yaml byte-same (P-LAW-transaction.failed_command_preserves_state)."""
    world = _World(tmp_path, apm_binary_path)
    world.declare(None)
    with world.serve():
        world.install()
        lock_path = world.project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        (row,) = lock["dependencies"]
        row.update(virtual_path=path, is_virtual=True)
        for record in lock["deployments"]:
            record.update(owners=[f"acme/tools/{path}"], active_owner=f"acme/tools/{path}")
        dump_yaml(lock, lock_path)
        world.declare(path)
        before = tree_bytes(world.project)
        old_hash = row["content_hash"]

        result = world.run("update", "--yes")
        after = tree_bytes(world.project)
    output = " ".join((result.stdout + result.stderr).split())
    new_row = load_yaml(lock_path)["dependencies"][0]

    if selectable:
        assert result.returncode == 0, output
        assert new_row["content_hash"] != old_hash, output
        assert world.deployed() == {"skills/alpha/SKILL.md", "skills/alpha/LICENSE"}, output
    else:
        assert result.returncode == 1, output
        assert path in output, output
        assert after == before, output
