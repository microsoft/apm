"""A Codex agent from an installed package always gets a description (#6780).

PROMISE: P-INV-I7 -- nothing is skipped silently: Codex rejects an agent role
whose description is blank, so a package agent without one is written with the
description the local-bundle path already derives (its first heading, else its
name), and an agent that declares one is written unchanged (source:
docs/src/content/docs/reference/cli/install.md).
CELL: OP=install SRC=local PRIM=agent TARGET=codex SCOPE=project
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I7")]

DECLARED = "---\nname: reviewer\ndescription: Reviews diffs\n---\n\n# Code Reviewer\n\nReview.\n"


def _install_codex_agent(world: World, body: str) -> Path:
    """Install a package whose only agent has *body* for Codex; return the TOML path."""
    factory = LocalPackageFactory(world.root / "r6780-codex")
    package = factory.create("t-codex-agent", version="1.0.0")
    agents = package.root / ".apm" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "reviewer.agent.md").write_text(body, encoding="ascii")
    result = driver.run(world, ["install", str(package.root), "--target", "codex"])
    assert result.returncode == 0, result.stdout + result.stderr
    return world.project / ".codex" / "agents" / "reviewer.toml"


@pytest.mark.parametrize(
    ("body", "description"),
    [
        ("# Code Reviewer\n\nReview the diff for bugs.\n", "Code Reviewer"),
        ("---\nname: reviewer\ndescription:\n---\n\n# Code Reviewer\n\nReview.\n", "Code Reviewer"),
        ("---\nname: reviewer\ndescription: '  '\n---\n\nReview without a heading.\n", "reviewer"),
    ],
    ids=["missing-uses-heading", "blank-uses-heading", "blank-without-heading-uses-name"],
)
def test_an_agent_without_a_description_gets_the_derived_one(
    lifecycle_world: World, body: str, description: str
) -> None:
    deployed = _install_codex_agent(lifecycle_world, body)
    agent = tomllib.loads(deployed.read_text(encoding="utf-8"))
    assert agent["description"] == description


def test_an_agent_with_a_description_is_written_byte_for_byte_as_before(
    lifecycle_world: World,
) -> None:
    deployed = _install_codex_agent(lifecycle_world, DECLARED)
    assert deployed.read_bytes() == (
        b'name = "reviewer"\n'
        b'description = "Reviews diffs"\n'
        b'developer_instructions = "# Code Reviewer\\n\\nReview."\n'
    )
