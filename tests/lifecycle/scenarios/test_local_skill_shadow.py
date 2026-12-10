"""A project skill that shadows a dependency skill replays everywhere (#5962).

PROMISE: P-INV-I1 -- the lockfile matches the deployed files: the project's
shadowing skill is recorded under the project with the project's bytes, never
under the dependency (source: docs/src/content/docs/reference/cli/install.md,
"Local files win on collision").
PROMISE: P-INV-I3 -- `install --frozen` agrees with what a plain install
recorded: a clean checkout replays without a hash mismatch.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
DEPLOYED={none, committed} FROZEN={no, yes}; the dependency ships a skill
with the same name as one in the project's .apm/skills.
"""

from __future__ import annotations

import hashlib
import shutil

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
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I3", "P-INV-I7"),
]

_PROJECT = b"---\nname: review\ndescription: Project override.\n---\nPROJECT\n"
_UPSTREAM = b"---\nname: review\ndescription: Upstream review skill.\n---\nUPSTREAM\n"
_SKILL = ".claude/skills/review/SKILL.md"
_NOTES = ".claude/skills/review/references/notes.md"


def _world(world: World) -> None:
    dep = world.project.parent / "acme"
    (dep / ".apm" / "skills" / "review" / "references").mkdir(parents=True)
    (dep / "apm.yml").write_text("name: acme\nversion: 1.0.0\n", encoding="ascii")
    (dep / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_UPSTREAM)
    (dep / ".apm" / "skills" / "review" / "references" / "notes.md").write_bytes(b"notes\n")
    (world.project / ".apm" / "skills" / "review").mkdir(parents=True)
    (world.project / ".apm" / "skills" / "review" / "SKILL.md").write_bytes(_PROJECT)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest.setdefault("dependencies", {})["apm"] = ["../acme"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def test_a_shadowing_project_skill_is_recorded_as_the_projects_and_replays(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _world(world)

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    # (c) the dependency's copy is shadowed, so none of its files mix in.
    assert not (world.project / _NOTES).exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    # (d) the dependency never claims the project's path or its hash.
    (dep,) = lock["dependencies"]
    assert _SKILL not in (dep.get("deployed_files") or [])
    assert _SKILL not in (dep.get("deployed_file_hashes") or {})
    # I1: the project's entry records the project's bytes.
    assert lock["local_deployed_file_hashes"][_SKILL] == _sha(_PROJECT)
    installed = _snapshot(world)

    # (a) a clean checkout replays with --frozen.
    shutil.rmtree(world.project / ".claude")
    shutil.rmtree(world.project / "apm_modules")
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert "do not match the hashes" not in frozen.stdout + frozen.stderr
    assert _snapshot(world) == installed

    # (b) another machine: a fresh APM home, the deployed files committed.
    shutil.rmtree(world.apm_home, ignore_errors=True)
    shutil.rmtree(world.project / "apm_modules")
    cold = driver.run(world, ("install",))
    assert cold.returncode == 0, (cold.stdout, cold.stderr)
    assert "no trustworthy local deployment baseline" not in cold.stdout + cold.stderr
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not (world.project / _NOTES).exists()
    # I2: a converged repeat changes nothing.
    assert _snapshot(world) == installed


def test_a_project_installed_before_the_fix_keeps_its_skill_and_drops_the_mixed_files(
    lifecycle_world: World,
) -> None:
    """An older lock claimed the project's skill for the dependency; the next install heals it."""
    world = lifecycle_world
    _world(world)
    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    # The shape an older build left: the dependency claims the shadowed skill,
    # with the project's hash, and its reference file sits beside it.
    notes = world.project / _NOTES
    notes.parent.mkdir(parents=True)
    notes.write_bytes(b"notes\n")
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    claimed = [".claude/skills/review", _SKILL, _NOTES]
    dep["deployed_files"] = sorted({*(dep.get("deployed_files") or []), *claimed})
    dep["deployed_file_hashes"] = {
        **(dep.get("deployed_file_hashes") or {}),
        _SKILL: _sha(_PROJECT),
        _NOTES: _sha(b"notes\n"),
    }
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    healed = driver.run(world, ("install",))
    assert healed.returncode == 0, (healed.stdout, healed.stderr)
    assert (world.project / _SKILL).read_bytes() == _PROJECT
    assert not notes.exists()
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dep,) = lock["dependencies"]
    assert _SKILL not in (dep.get("deployed_files") or [])
    assert lock["local_deployed_file_hashes"][_SKILL] == _sha(_PROJECT)
    healed_state = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == healed_state
