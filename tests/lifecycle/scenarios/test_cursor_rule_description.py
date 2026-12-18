"""A Cursor rule derived from an installed instruction gets a readable description (#6792).

PROMISE: P-INV-I7 -- nothing is skipped silently: an instruction without a
description is written as a Cursor rule whose description comes from its first
prose or heading line, past HTML comments and code fences, with a numbered
heading kept whole; a declared description is written unchanged (source:
docs/src/content/docs/reference/targets-matrix.md).
CELL: OP=install SRC=local PRIM=instruction TARGET=cursor SCOPE=project
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I7")]


def _install_cursor_rule(world: World, body: str) -> Path:
    """Install a package whose only instruction has *body* for Cursor; return the rule path."""
    factory = LocalPackageFactory(world.root / "r6792-cursor")
    package = factory.create("t-cursor-rule", version="1.0.0")
    instructions = package.root / ".apm" / "instructions"
    instructions.mkdir(parents=True, exist_ok=True)
    (instructions / "style.instructions.md").write_text(body, encoding="ascii")
    result = driver.run(world, ["install", str(package.root), "--target", "cursor"])
    assert result.returncode == 0, result.stdout + result.stderr
    return world.project / ".cursor" / "rules" / "style.mdc"


@pytest.mark.parametrize(
    ("body", "description"),
    [
        (
            "<!-- markdownlint-disable MD041 -->\n# Testing conventions\n\nBody.\n",
            "Testing conventions",
        ),
        (
            "```sql\nSELECT 1\n```\nAlways parameterize SQL queries.\n",
            "Always parameterize SQL queries",
        ),
        ("# 1. Python style\n\nUse type hints.\n", "1. Python style"),
    ],
    ids=["past-html-comment", "past-code-fence", "numbered-heading-whole"],
)
def test_a_rule_without_a_description_gets_a_readable_one(
    lifecycle_world: World, body: str, description: str
) -> None:
    rule = _install_cursor_rule(lifecycle_world, "---\napplyTo: '**/*.py'\n---\n\n" + body)
    lines = rule.read_text(encoding="utf-8").splitlines()
    line = next(line for line in lines if line.startswith("description:"))
    assert yaml.safe_load(line)["description"] == description


def test_a_declared_description_is_written_unchanged(lifecycle_world: World) -> None:
    """Control: the whole rule is byte-identical to what main writes for it."""
    rule = _install_cursor_rule(
        lifecycle_world,
        "---\ndescription: Python style rules\napplyTo: '**/*.py'\n---\n\n# 1. Python style\n",
    )
    assert rule.read_bytes() == (
        b"---\ndescription: Python style rules\nglobs: **/*.py\n---\n\n# 1. Python style\n"
    )
