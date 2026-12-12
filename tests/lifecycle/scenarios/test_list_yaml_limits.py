"""apm list reads YAML through APM's shared bounded loader (#5994).

PROMISE: P-LAW-list.read_only -- a file the loader rejects is reported for that
file only; the listing completes and every other item reads as before
(source: docs/src/content/docs/reference/cli/list.md).

Cells, one per place a skill's frontmatter comes from: the project and the user
home plant one skill whose frontmatter is over the loader's limits next to a
well-formed control skill. A package's skill is refused at install by the same
loader, and a deployed copy changed afterwards is still listed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-list.read_only", "P-LAW-list.json_contract"),
]


def _wide_yaml(levels: int = 8) -> str:
    rows = ["l0: &l0 [" + ",".join(['"xxxxxxxxxx"'] * 10) + "]"]
    rows += [f"l{i}: &l{i} [" + ",".join([f"*l{i - 1}"] * 10) + "]" for i in range(1, levels)]
    return "\n".join(rows) + "\n"


def _skill_md(name: str, extra: str = "") -> str:
    return f"---\nname: {name}\n{extra}description: {name} skill\n---\n\nUse {name}.\n"


def _plant(root: Path, name: str, extra: str = "") -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "SKILL.md").write_text(_skill_md(name, extra), encoding="utf-8")


def _list(world: World, *args: str):
    return driver.run(world, ["list", "-t", "claude", "-f", "json", *args])


def _by_name(stdout: str, field: str) -> dict[str, object]:
    return {item["name"]: item.get(field) for item in json.loads(stdout)["items"]}


@pytest.mark.parametrize("where", ["project", "user"])
def test_list_reports_a_skill_over_the_yaml_limits_without_metadata(
    lifecycle_world: World, where: str
) -> None:
    base = lifecycle_world.project if where == "project" else lifecycle_world.home
    skills = base / ".claude" / "skills"
    _plant(skills, f"{where}-plain")
    _plant(skills, f"{where}-wide", _wide_yaml())
    result = _list(lifecycle_world, *(["-g"] if where == "user" else []))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    found = _by_name(result.stdout, "description")
    assert found[f"{where}-plain"] == f"{where}-plain skill", found
    assert found[f"{where}-wide"] is None, found


def test_a_package_skill_over_the_yaml_limits_is_refused_at_install_and_listed_modified(
    lifecycle_world: World,
) -> None:
    """Control: install already reads package frontmatter through the bounded loader and
    refuses it; a deployed copy changed after install is still listed, as modified."""
    factory = LocalPackageFactory(lifecycle_world.root / "r5994")
    refused = factory.create("t-yaml-wide", version="1.0.0")
    factory.add_skill(refused, "pkg-wide", _skill_md("pkg-wide", _wide_yaml()))
    skills = lifecycle_world.project / ".claude" / "skills"
    result = driver.run(lifecycle_world, ["install", str(refused.root), "--target", "claude"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert not (skills / "pkg-wide").exists(), result.stdout

    package = factory.create("t-yaml", version="1.0.0")
    factory.add_skill(package, "pkg-plain", _skill_md("pkg-plain"))
    factory.add_skill(package, "pkg-edited", _skill_md("pkg-edited"))
    result = driver.run(lifecycle_world, ["install", str(package.root), "--target", "claude"])
    assert result.returncode == 0, result.stdout + result.stderr
    deployed = skills / "pkg-edited" / "SKILL.md"
    deployed.write_text(_skill_md("pkg-edited", _wide_yaml()), encoding="utf-8")
    result = _list(lifecycle_world)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    states = _by_name(result.stdout, "state")
    assert states == {"pkg-plain": "ok", "pkg-edited": "modified"}, states
