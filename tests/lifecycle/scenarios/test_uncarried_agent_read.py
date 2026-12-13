"""A package file the target cannot carry never aborts the install (#5931 review).

PROMISE: P-INV-I7 -- nothing is skipped silently and an uncarried primitive never
fails the install of the ones the target carries (source: docs/src/content/docs/
reference/cli/install.md).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I7")]


def _project_files(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(project).parts
    }


@pytest.mark.parametrize("target", ["agent-skills", "pi", "copilot"])
def test_a_non_utf8_agent_file_is_skipped_and_the_skill_still_deploys(
    lifecycle_world: World, target: str
) -> None:
    """A package agent file that is not UTF-8 is skipped with a warning; the skill still
    deploys, the lock records exactly what is on disk, and a repeat changes nothing.
    agent-skills and pi already behaved so on v0.40.2; copilot failed the install."""
    factory = LocalPackageFactory(lifecycle_world.root / "r5931-latin1")
    package = factory.create("t-latin1", version="1.0.0")
    factory.add_skill(package, "t-latin1", "---\nname: t-latin1\ndescription: hc\n---\n\nUse.\n")
    agents = package.root / ".apm" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "reviewer.agent.md").write_bytes(
        b"---\nname: reviewer\ndescription: r\xe9sum\xe9\n---\n\nReview.\n"
    )
    argv = ["install", str(package.root), "--target", target]
    result = driver.run(lifecycle_world, argv)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Traceback" not in output, output
    assert any("reviewer.agent.md" in line for line in output.splitlines()), output
    project = lifecycle_world.project
    deployed = [
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_file() and "apm_modules" not in path.relative_to(project).parts
    ]
    assert any(path.endswith("t-latin1/SKILL.md") for path in deployed), deployed
    assert not any("reviewer" in path for path in deployed), deployed
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    recorded = [path for row in lock["dependencies"] for path in row.get("deployed_files", [])]
    assert recorded, lock
    assert not any("reviewer" in path for path in recorded), recorded
    assert all((project / path).exists() for path in recorded), recorded
    before = _project_files(project)
    again = driver.run(lifecycle_world, argv)
    assert again.returncode == 0, again.stdout + again.stderr
    assert _project_files(project) == before, again.stdout
