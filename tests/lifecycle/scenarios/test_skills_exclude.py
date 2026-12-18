"""`skills: {exclude: [...]}` keeps a collection except the named skills (#3203).

PROMISE: P-INV-I1 / P-INV-I2 / P-INV-I7 -- one effective selection decides what
deploys, what the lock records and what a frozen replay accepts; a bad
declaration fails with nothing written.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
SELECT=skills.exclude.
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


def _declare(world: World, skills: str) -> None:
    lib = world.project.parent / "lib"
    if not lib.exists():
        lib.mkdir()
        (lib / "apm.yml").write_text("name: lib\nversion: 1.0.0\n", encoding="ascii")
        for name in ("build", "lint", "review"):
            _skill(lib, name)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": "../lib", "skills": yaml.safe_load(skills)}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _deployed(world: World) -> list[str]:
    root = world.project / _SKILLS
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def _lock(world: World) -> dict:
    return yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _locked_lib(world: World) -> dict:
    (row,) = [d for d in _lock(world)["dependencies"] if "lib" in str(d.get("local_path", ""))]
    return row


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def test_exclude_keeps_every_other_skill_and_records_intent(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "review"]
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["lint"]
    assert row["skill_subset"] == ["build", "review"]
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    assert manifest["dependencies"]["apm"][0]["skills"] == {"exclude": ["lint"]}

    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed

    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _snapshot(world) == installed


def test_empty_exclude_deploys_everything(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: []}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "lint", "review"]
    assert _locked_lib(world)["skill_exclude"] == []


def test_excluding_every_skill_is_a_deliberate_zero(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [build, lint, review]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == []
    row = _locked_lib(world)
    assert row["skill_exclude"] == ["build", "lint", "review"]
    assert not row.get("skill_subset")
    again = driver.run(world, ("install", "--frozen"))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _deployed(world) == []


def test_unknown_excluded_name_fails_and_writes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [nope]}")
    before = _snapshot(world)
    result = driver.run(world, ("install",))
    assert result.returncode != 0
    assert "nope" in result.stdout + result.stderr
    assert not (world.project / "apm.lock.yaml").exists()
    assert _snapshot(world) == before


@pytest.mark.parametrize(
    "skills", ["{}", "{include: [a]}", "{exclude: lint}", "{exclude: [a], x: 1}"]
)
def test_malformed_object_fails_and_writes_nothing(lifecycle_world: World, skills: str) -> None:
    world = lifecycle_world
    _declare(world, skills)
    result = driver.run(world, ("install",))
    assert result.returncode != 0
    assert "skills" in result.stdout + result.stderr
    assert _deployed(world) == []


def test_cli_skill_on_an_exclude_dependency_is_a_mode_change_error(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    assert driver.run(world, ("install",)).returncode == 0
    before = _snapshot(world)
    result = driver.run(world, ("install", "../lib", "--skill", "review"))
    assert result.returncode != 0
    assert "exclude" in (result.stdout + result.stderr)
    assert "apm.yml" in (result.stdout + result.stderr)
    assert _snapshot(world) == before


def test_editing_the_exclusion_is_replayed_by_update_install(lifecycle_world: World) -> None:
    world = lifecycle_world
    _declare(world, "{exclude: [lint]}")
    assert driver.run(world, ("install",)).returncode == 0
    _declare(world, "{exclude: [review]}")
    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world) == ["build", "lint"]
    assert _locked_lib(world)["skill_exclude"] == ["review"]
