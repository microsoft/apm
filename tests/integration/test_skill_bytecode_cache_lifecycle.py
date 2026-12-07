"""#5829: install and update remove bytecode caches from the skill folders APM deploys.

PROMISE: P-INV-I5 -- each command writes only its declared write set: an
APM-owned skill folder matches what APM deployed, and nothing outside it is
touched (source: .agents/skills/apm-lifecycle-tests, I5).
CELL: OP=install|update SRC=local PRIM=skill SCOPE=project TGT=copilot
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I5"),
]

_SKILL = b"---\nname: review\ndescription: Fixture review\n---\n# review\nFrom the package.\n"
_DEPLOYED = ".agents/skills/review"
_CACHES = ("__pycache__/helper.cpython-312.pyc", "scripts/__pycache__/run.cpython-312.pyc")
_KEPT = ("loose.pyc", "notes.txt")


class _World:
    def __init__(self, tmp_path: Path, binary: Path, layout: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=os.environ)
        factory = LocalPackageFactory(self.isolated.work_root)
        source = factory.create("review")
        self.skill_source = (
            source.root if layout == "native" else source.root / ".apm" / "skills" / "review"
        )
        self.skill_source.mkdir(parents=True, exist_ok=True)
        (self.skill_source / "SKILL.md").write_bytes(_SKILL)
        (self.skill_source / "scripts").mkdir()
        (self.skill_source / "scripts" / "run.py").write_text("print('run')\n", "utf-8")
        self.source_root = source.root
        self.consumer = factory.create(
            "consumer", targets=("copilot",), dependencies=({"path": str(source.root)},)
        )
        self.deployed = self.consumer.root / _DEPLOYED
        self.runner = ApmLifecycleRunner((str(binary),))

    def install(self, *extra: str) -> CommandResult:
        env = self.isolated.subprocess_env(overrides={"NO_COLOR": "1"})
        result = self.runner.run(
            ("install", "--no-policy", *extra),
            cwd=self.consumer.root,
            env=env,
            scenario_id="5829",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    def uninstall(self) -> CommandResult:
        env = self.isolated.subprocess_env(overrides={"NO_COLOR": "1"})
        return self.runner.run(
            ("uninstall", "--verbose", str(self.source_root)),
            cwd=self.consumer.root,
            env=env,
            scenario_id="5829-uninstall",
        )

    def plant(self, root: Path, *relatives: str) -> None:
        for relative in relatives:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x00cache")


@pytest.mark.parametrize("layout", ["native", "subskills"])
@pytest.mark.parametrize("change", ["unchanged", "changed"])
def test_install_removes_bytecode_caches_from_a_deployed_skill(
    tmp_path: Path, apm_binary_path: Path, layout: str, change: str
) -> None:
    world = _World(tmp_path, apm_binary_path, layout)
    world.install()
    world.plant(world.deployed, *_CACHES, *_KEPT)
    expected = _SKILL
    if change == "changed":
        expected = _SKILL.replace(b"From the package.", b"From the package, v2.")
        (world.skill_source / "SKILL.md").write_bytes(expected)

    world.install()

    assert [c for c in _CACHES if (world.deployed / c).exists()] == []
    assert not (world.deployed / "__pycache__").exists()
    assert not (world.deployed / "scripts" / "__pycache__").exists()
    assert all((world.deployed / kept).is_file() for kept in _KEPT)
    assert (world.deployed / "SKILL.md").read_bytes() == expected
    assert (world.deployed / "scripts" / "run.py").is_file()


def test_a_cache_only_reinstall_takes_the_unchanged_path_and_prunes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "subskills")
    world.install()
    anchor = os.stat(world.deployed / "SKILL.md")
    world.plant(world.deployed, *_CACHES)

    world.install()

    # The unchanged path leaves identical members in place; a full copy rewrites them.
    assert os.stat(world.deployed / "SKILL.md").st_ino == anchor.st_ino
    assert not (world.deployed / "__pycache__").exists()
    assert not (world.deployed / "scripts" / "__pycache__").exists()
    assert (world.deployed / "SKILL.md").read_bytes() == _SKILL


def test_a_cache_holding_a_nested_other_file_is_kept_whole_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    world.install()
    world.plant(world.deployed, _CACHES[0], "__pycache__/keep/notes.txt")

    result = world.install("--verbose")

    output = " ".join((result.stdout + result.stderr).split())
    assert f"Kept the bytecode cache in {_DEPLOYED}" in output, output
    assert (world.deployed / "__pycache__" / "keep" / "notes.txt").is_file()
    assert (world.deployed / _CACHES[0]).is_file()


def test_a_package_shipped_bytecode_cache_is_never_deployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    world.plant(world.skill_source, *_CACHES)

    world.install()

    assert (world.deployed / "SKILL.md").read_bytes() == _SKILL
    assert [c for c in _CACHES if (world.deployed / c).exists()] == []


def test_a_user_skill_folder_keeps_its_bytecode_cache(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    mine = world.consumer.root / ".agents" / "skills" / "mine"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_bytes(b"---\nname: mine\ndescription: Mine\n---\n# mine\n")
    world.plant(mine, *_CACHES)

    world.install()
    world.install()

    assert all((mine / cache).is_file() for cache in _CACHES)


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as a non-root user"
)
def test_a_cache_that_cannot_be_removed_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    world.install()
    world.plant(world.deployed, _CACHES[0])
    cache = world.deployed / "__pycache__"
    cache.chmod(0o555)
    try:
        result = world.install()
    finally:
        cache.chmod(0o755)

    output = " ".join((result.stdout + result.stderr).split())
    assert f"Kept the bytecode cache in {_DEPLOYED}" in output, output
    assert (world.deployed / _CACHES[0]).is_file()
    assert (world.deployed / "SKILL.md").read_bytes() == _SKILL


def test_a_cache_holding_another_file_is_kept_and_named_in_verbose_output(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    world.install()
    world.plant(world.deployed, _CACHES[0], "__pycache__/notes.txt")

    result = world.install("--verbose")

    output = " ".join((result.stdout + result.stderr).split())
    assert f"Kept the bytecode cache in {_DEPLOYED}" in output, output
    assert (world.deployed / "__pycache__" / "notes.txt").is_file()
    assert (world.deployed / _CACHES[0]).is_file()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
@pytest.mark.parametrize("link", ["file", "directory"])
def test_a_link_inside_a_cache_survives_install_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, link: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "native")
    world.install()
    outside = tmp_path / "outside"
    outside.mkdir()
    world.plant(world.deployed, _CACHES[0])
    if link == "file":
        target = outside / "target.cpython-312.pyc"
        target.write_bytes(b"\x00outside")
        planted = world.deployed / "__pycache__" / "linked.cpython-312.pyc"
    else:
        target = outside / "dir"
        world.plant(target, "inner.cpython-312.pyc")
        planted = world.deployed / "__pycache__" / "linked"
    planted.symlink_to(target)
    before = sorted(p.name for p in outside.rglob("*"))

    def assert_kept(output: str) -> None:
        assert os.path.lexists(planted), output
        assert planted.is_symlink() and planted.resolve() == target.resolve(), output
        assert (world.deployed / _CACHES[0]).is_file(), output
        assert sorted(p.name for p in outside.rglob("*")) == before, output
        assert f"Kept the bytecode cache in {_DEPLOYED}" in output or _DEPLOYED in output, output

    installed = world.install("--verbose")
    assert_kept(" ".join((installed.stdout + installed.stderr).split()))
    assert f"Kept the bytecode cache in {_DEPLOYED}" in " ".join(installed.stdout.split())

    removed = world.uninstall()
    output = " ".join((removed.stdout + removed.stderr).split())
    assert_kept(output)
