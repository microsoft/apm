"""``manifest.content_types`` judges a primitive kind reached through a directory link.

PROMISE: P-INV-I4 -- an org policy restriction never widens what install
deploys (source: docs/src/content/docs/reference/policy-schema.md, manifest
content_types). A package whose ``.apm/agents`` is a directory symlink is
judged exactly as one with a real ``agents`` directory: a link that leaves the
package is refused when the package is acquired, a link inside the package
is counted as the ``agent`` kind and refused by an ``allow: [skill]`` policy,
and with no policy the agent deploys through the link (the control that keeps
the other two cells from passing vacuously).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios.test_policy_promises import _serve_policy
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4", "P-INV-I7"),
]

_SKILLS_ONLY = {
    "name": "skills-only",
    "version": "1.0",
    "enforcement": "block",
    "manifest": {"content_types": {"allow": ["skill"]}},
}
_STATE_FILES = ("apm.yml", "apm.lock.yaml")


def _linked_package(world, *, inside: bool) -> str:
    """A skill plus an agent whose ``.apm/agents`` directory is a symlink."""
    factory = LocalPackageFactory(world.root / "linked")
    package = factory.create("t-linked", version="1.0.0")
    factory.add_skill(package, "t-linked", "---\nname: t-linked\ndescription: d.\n---\n\nUse.\n")
    factory.add_agent(package, "reviewer", "---\nname: reviewer\ndescription: r.\n---\n\nReview.\n")
    root = Path(package.root)
    agents = root / ".apm" / "agents"
    # A plain .md name: only the (linked) .apm/agents directory makes it an agent,
    # so a refusal cannot come from the .agent.md suffix alone.
    (agents / "reviewer.agent.md").rename(agents / "reviewer.md")
    if inside:
        shutil.move(str(agents), str(root / "shared-agents"))
        os.symlink(Path("..") / "shared-agents", agents, target_is_directory=True)
    else:
        target = world.root / "elsewhere-agents"
        shutil.move(str(agents), str(target))
        os.symlink(target, agents, target_is_directory=True)
    return str(root)


def _deployed_agents(world) -> list[str]:
    return sorted(
        path.relative_to(world.project).as_posix()
        for path in world.project.rglob("reviewer*")
        if "apm_modules" not in path.parts
    )


def _deployed_skills(world) -> list[str]:
    """Every deployed copy of the package's bundled skill, outside ``apm_modules``."""
    return sorted(
        path.relative_to(world.project).as_posix()
        for path in world.project.rglob("t-linked")
        if path.is_dir() and "apm_modules" not in path.parts
    )


def _state(world) -> dict[str, bytes | None]:
    return {
        name: (world.project / name).read_bytes() if (world.project / name).exists() else None
        for name in _STATE_FILES
    }


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_a_kind_directory_linked_outside_the_package_is_refused(lifecycle_world) -> None:
    world = lifecycle_world
    _serve_policy(world, "policy-linked-outside", _SKILLS_ONLY)
    spec = _linked_package(world, inside=False)
    before = _state(world)

    result = driver.run(world, ["install", spec])

    assert result.returncode == 1, _text(result)
    assert _deployed_agents(world) == [], _text(result)
    # Refused before any deploy write: the bundled skill never lands either.
    assert not (world.project / ".agents/skills/t-linked").exists(), _text(result)
    assert _deployed_skills(world) == [], _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    assert "escapes the package root" in _text(result), _text(result)


def test_a_kind_directory_linked_inside_the_package_is_counted(lifecycle_world) -> None:
    world = lifecycle_world
    _serve_policy(world, "policy-linked-inside", _SKILLS_ONLY)
    spec = _linked_package(world, inside=True)
    before = _state(world)

    result = driver.run(world, ["install", spec])

    assert result.returncode == 1, _text(result)
    assert _deployed_agents(world) == [], _text(result)
    # Refused before any deploy write: the bundled skill never lands either.
    assert not (world.project / ".agents/skills/t-linked").exists(), _text(result)
    assert _deployed_skills(world) == [], _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    text = _text(result)
    assert "ships agent" in text and "content_types" in text, text


def test_without_policy_the_linked_kind_deploys(lifecycle_world) -> None:
    """Control: the in-package link is a real agent directory to the installer."""
    world = lifecycle_world
    spec = _linked_package(world, inside=True)

    result = driver.run(world, ["install", spec])

    assert result.returncode == 0, _text(result)
    assert _deployed_agents(world) == [".github/agents/reviewer.agent.md"], _text(result)
    # The skill-absence oracle of the refusal cells sees a deployed skill.
    assert ".agents/skills/t-linked" in _deployed_skills(world), _deployed_skills(world)
