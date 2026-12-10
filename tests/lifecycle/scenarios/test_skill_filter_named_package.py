"""`install <pkg> --skill X` filters only the package named on the command line (#5961).

PROMISE: P-INV-I7 -- nothing is skipped silently and a failed command
preserves state: `--skill X` narrows the named package, a transitive
dependency keeps the skills its parent declared for it, and a miss on the
named package fails with nothing written
(source: docs/src/content/docs/reference/cli/install.md, `--skill`).
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
SELECT=--skill; the named package depends on a package that lacks X.
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_SKILLS = ".claude/skills"


def _skill(root, name: str) -> None:
    folder = root / ".apm" / "skills" / name
    folder.mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_text(text, encoding="ascii")


def _world(world: World) -> None:
    child = world.project.parent / "child"
    child.mkdir()
    (child / "apm.yml").write_text("name: child\nversion: 1.0.0\n", encoding="ascii")
    _skill(child, "grill-me")
    _skill(child, "other")
    parent = world.project.parent / "parent"
    parent.mkdir()
    (parent / "apm.yml").write_text(
        "name: parent\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../child\n      skills: [grill-me]\n",
        encoding="ascii",
    )
    _skill(parent, "awesome-skill")
    _skill(parent, "unpicked")
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def test_skill_filter_narrows_the_named_package_and_not_its_dependencies(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)

    result = driver.run(world, ("install", "../parent", "--skill", "awesome-skill"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "matched no declared skills" not in result.stdout + result.stderr
    deployed = sorted(p.name for p in (world.project / _SKILLS).iterdir())
    # The named package is narrowed to X; its dependency keeps the subset
    # its parent declared for it, not the CLI filter.
    assert deployed == ["awesome-skill", "grill-me"]
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    claimed = {
        path
        for dep in lock["dependencies"]
        for path in dep.get("deployed_files") or []
        if path.startswith(_SKILLS + "/")
    }
    assert {path.split("/")[2] for path in claimed} == {"awesome-skill", "grill-me"}

    # I2: a converged repeat changes nothing.
    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed


def test_an_unrestricted_dependency_keeps_every_skill_including_the_requested_one(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)
    lib = world.project.parent / "lib"
    lib.mkdir()
    (lib / "apm.yml").write_text("name: lib\nversion: 1.0.0\n", encoding="ascii")
    _skill(lib, "awesome-skill")
    _skill(lib, "lib-extra")
    (world.project.parent / "parent" / "apm.yml").write_text(
        "name: parent\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../lib\n", encoding="ascii"
    )

    result = driver.run(world, ("install", "../parent", "--skill", "awesome-skill"))
    assert result.returncode == 0, (result.stdout, result.stderr)
    deployed = sorted(p.name for p in (world.project / _SKILLS).iterdir())
    # The unrestricted dependency ships the requested skill too, and keeps all of it.
    assert deployed == ["awesome-skill", "lib-extra"]
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (locked_lib,) = [d for d in lock["dependencies"] if "lib" in str(d.get("repo_url", ""))]
    assert not locked_lib.get("skill_subset")
    assert f"{_SKILLS}/lib-extra" in (locked_lib.get("deployed_files") or [])


def test_skill_filter_missing_from_the_named_package_fails_and_writes_nothing(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)
    manifest_before = (world.project / "apm.yml").read_bytes()
    before = _snapshot(world)

    result = driver.run(world, ("install", "../parent", "--skill", "grill-me"))
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "matched no declared skills" in result.stdout + result.stderr
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert not (world.project / "apm.lock.yaml").exists()
    assert not (world.project / _SKILLS).exists()
    assert _snapshot(world) == before
