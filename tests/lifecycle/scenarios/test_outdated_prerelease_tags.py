"""``apm outdated`` reads SemVer pre-release tags (#6646).

PROMISE: P-INV-I8 -- ``apm outdated`` reports a tag-pinned dependency as
outdated when a newer comparable tag exists: a STABLE pin compares against
the latest STABLE tag, a PRE-RELEASE pin against every tag in SemVer order
(source: docs/src/content/docs/reference/cli/outdated.md).
CELL: OP=outdated SRC=git PRIM=skill SCOPE=project LOCK=consistent
"""

from __future__ import annotations

import json

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I8"),
]


def _org(world: World) -> str:
    return world.packages["p-skill:git"].spec.split("/", 1)[0]


def _pinned_row(world: World, repo: str, first: str, later: tuple[str, ...]) -> dict:
    """Serve *repo* tagged *first*, install it pinned there, add *later* tags; one row."""
    slug = f"{_org(world)}/{repo}"
    tree = world.root / "published-src" / repo
    tree.mkdir(parents=True)
    (tree / "SKILL.md").write_text(
        f"---\nname: {repo}\ndescription: {repo}.\n---\n{repo}\n", encoding="ascii"
    )
    world.services.publish(slug, tree, tag=first)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest.setdefault("dependencies", {})["apm"] = [f"{slug}#{first}"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    installed = driver.run(world, ["install"])
    assert installed.returncode == 0, installed.stdout + installed.stderr
    for tag in later:
        world.services.publish_revision(slug, {"NOTES.md": tag}, tag=tag)
    result = driver.run(world, ["outdated", "--format", "json"])
    assert result.returncode in (0, 1), result.stdout + result.stderr
    rows = [row for row in json.loads(result.stdout)["data"]["packages"] if repo in row["package"]]
    assert len(rows) == 1, result.stdout
    return rows[0]


@pytest.mark.parametrize(
    ("first", "later", "latest", "status"),
    [
        ("v1.0.0", ("v1.5.0", "v2.0.0-beta.1"), "v1.5.0", "outdated"),
        ("v1.0.0-rc.1", ("v1.0.0-rc.2",), "v1.0.0-rc.2", "outdated"),
        ("v1.0.0-rc.1", ("v1.0.0",), "v1.0.0", "outdated"),
        ("v1.0.0", ("v2.0.0-beta.1",), "v1.0.0", "up-to-date"),
        ("v1.0.0", ("v1.1.0",), "v1.1.0", "outdated"),
    ],
    ids=[
        "stable-pin-sees-newer-stable-past-a-pre-release",
        "pre-release-pin-sees-newer-pre-release",
        "pre-release-pin-sees-its-release",
        "stable-pin-ignores-a-newer-pre-release",
        "control-no-pre-release",
    ],
)
def test_outdated_compares_pre_release_tags_by_the_pin_kind(
    lifecycle_world: World, first: str, later: tuple[str, ...], latest: str, status: str
) -> None:
    row = _pinned_row(lifecycle_world, "pre-tags", first, later)
    assert (row["status"], row["latest"]) == (status, latest), row
