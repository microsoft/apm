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


@pytest.mark.parametrize("target", ["copilot", "copilot,claude", "agent-skills"])
def test_a_non_utf8_agent_file_is_named_once_and_its_printed_remedy_deploys_it(
    lifecycle_world: World, target: str
) -> None:
    """One warning line names the decode failure, however many targets rediscover the
    file, and its remedy converges: re-saving the file as UTF-8 and running the printed
    command clears the warning and deploys the agent with the project's targets (I9)."""
    import re

    factory = LocalPackageFactory(lifecycle_world.root / "utf8-remedy")
    package = factory.create("t-utf8", version="1.0.0")
    factory.add_skill(package, "t-utf8", "---\nname: t-utf8\ndescription: hc\n---\n\nUse.\n")
    agents = package.root / ".apm" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    agent = agents / "reviewer.agent.md"
    agent.write_bytes(b"---\nname: reviewer\ndescription: r\xe9sum\xe9\n---\n\nReview.\n")

    result = driver.run(lifecycle_world, ["install", str(package.root), "--target", target])
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    named = [line for line in output.splitlines() if "reviewer.agent.md" in line]
    assert len(named) == 1, output
    assert "is not valid UTF-8" in named[0], named
    assert "permissions" not in named[0], named
    (command,) = re.findall(r"run '(apm install[^']*)'", named[0])

    agent.write_text(agent.read_bytes().decode("latin-1"), encoding="utf-8")
    fixed = driver.run(lifecycle_world, command)
    fixed_output = fixed.stdout + fixed.stderr
    assert fixed.returncode == 0, fixed_output
    assert "reviewer.agent.md" not in fixed_output, fixed_output
    # The printed command runs with the project's own targets (copilot in this world).
    deployed = lifecycle_world.project / ".github" / "agents" / "reviewer.agent.md"
    assert "r\u00e9sum\u00e9" in deployed.read_text(encoding="utf-8")


def test_two_non_utf8_agent_files_with_one_name_are_each_named(lifecycle_world: World) -> None:
    """A root reviewer.agent.md and .apm/agents/reviewer.agent.md are distinct files:
    each gets its own line, with a path that tells them apart (I9 per file, I7)."""
    factory = LocalPackageFactory(lifecycle_world.root / "utf8-twins")
    package = factory.create("t-twins", version="1.0.0")
    factory.add_skill(package, "t-twins", "---\nname: t-twins\ndescription: hc\n---\n\nUse.\n")
    latin1 = b"---\nname: reviewer\ndescription: r\xe9sum\xe9\n---\n\nReview.\n"
    (package.root / "reviewer.agent.md").write_bytes(latin1)
    agents = package.root / ".apm" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "reviewer.agent.md").write_bytes(latin1)

    result = driver.run(lifecycle_world, ["install", str(package.root), "--target", "copilot"])
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    named = [line for line in output.splitlines() if "is not valid UTF-8" in line]
    assert len(named) == 2, output
    assert any(".apm/agents/reviewer.agent.md" in line for line in named), named
    assert any(".apm/agents/" not in line for line in named), named


def test_a_non_utf8_context_file_is_still_named(lifecycle_world: World) -> None:
    """Only agent files are named by the agent classification; an undecodable context
    file keeps its own warning, so it is never dropped silently (I7)."""
    factory = LocalPackageFactory(lifecycle_world.root / "utf8-context")
    package = factory.create("t-context", version="1.0.0")
    factory.add_skill(package, "t-context", "---\nname: t-context\ndescription: hc\n---\n\nUse.\n")
    context = package.root / ".apm" / "context"
    context.mkdir(parents=True, exist_ok=True)
    (context / "info.context.md").write_bytes(b"---\ndescription: r\xe9sum\xe9\n---\n\nInfo.\n")

    result = driver.run(lifecycle_world, ["install", str(package.root), "--target", "copilot"])
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "info.context.md" in output, output
