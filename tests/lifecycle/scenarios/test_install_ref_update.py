"""Updating the ref of an object-form dependency from the command line (#5154, #7644).

PROMISE: P-INV-I5 -- ``apm install <pkg>#<ref>`` on a dependency apm.yml
declares as an object changes only that entry's ``ref`` (a ``git:`` entry) or
``version`` (an ``id:`` registry entry); its other fields (skills, targets,
alias) are the user's and survive (source: install/package_resolution.py
merge_structured_entry_into_current_deps).

A bare ``apm install <pkg>`` (no ref) on that entry is already in apm.yml
and leaves it unchanged; that contract is kept here as a control. A named
``--skill`` keeps every declared field too and only adds to ``skills`` (#7664);
``--target`` selects where the run deploys, never the entry's ``targets``.
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world.scopes import use_registry

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I5"),
]

_SLUG = "lifecycle/p-skill"
_OBJECT = {
    "git": _SLUG,
    "ref": "v1.0.0",
    "skills": ["p-skill"],
    "targets": ["copilot"],
    "alias": "kit",
}


def _declare_object_entry(world) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {})["apm"] = [dict(_OBJECT)]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _declared(world) -> list:
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    return data["dependencies"]["apm"]


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param([f"{_SLUG}#v2.0.0"], [{**_OBJECT, "ref": "v2.0.0"}], id="ref-update-keeps"),
        pytest.param([_SLUG], [_OBJECT], id="bare-positional-unchanged"),
        pytest.param(
            [f"{_SLUG}#v2.0.0", "--skill", "*"], [f"{_SLUG}#v2.0.0"], id="skill-reset-with-ref"
        ),
        pytest.param([_SLUG, "--skill", "p-skill"], [_OBJECT], id="skill-named-keeps"),
        pytest.param(
            [f"{_SLUG}#v2.0.0", "--skill", "p-skill"],
            [{**_OBJECT, "ref": "v2.0.0"}],
            id="skill-named-with-ref-keeps",
        ),
        pytest.param(
            [_SLUG, "--skill", "p-skill", "--target", "claude"],
            [_OBJECT],
            id="skill-named-target-keeps",
        ),
    ],
)
def test_install_with_a_ref_changes_only_the_ref_of_an_object_entry(
    request: pytest.FixtureRequest, lifecycle_world, args: list, expected: list
) -> None:
    """``#v2.0.0`` keeps skills/targets/alias; a bare positional leaves the entry as is;
    ``--skill '*'`` with a ref still resets the entry; a named ``--skill`` keeps it."""
    world = lifecycle_world
    world.services.publish_revision(_SLUG, {"CHANGELOG.md": "v2\n"}, tag="v2.0.0")
    _declare_object_entry(world)
    assert driver.run(world, ["install"]).returncode == 0

    result = driver.run(world, ["install", *args])

    assert result.returncode == 0, _text(result)
    if request.node.callspec.id.startswith("skill-named-"):
        from apm_cli.deps.lockfile import LockFile

        rows = LockFile.read(world.project / "apm.lock.yaml").get_all_dependencies()
        (locked,) = [row for row in rows if row.repo_url.endswith(_SLUG)]
        assert locked.source != "registry", _text(result)
    assert _declared(world) == expected, _text(result)


_ID_ENTRY = {
    "id": _SLUG,
    "version": "1.0.0",
    "skills": ["p-skill"],
    "targets": ["copilot"],
    "alias": "kit",
}


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            [f"{_SLUG}#1.1.0"], [{**_ID_ENTRY, "version": "1.1.0"}], id="version-update-keeps"
        ),
    ],
)
def test_install_with_a_version_changes_only_the_version_of_an_id_entry(
    lifecycle_world, args: list, expected: list
) -> None:
    """An ``id:`` entry keeps skills/targets/alias when ``#1.1.0`` names a new
    version (main: the entry was replaced by ``id`` + ``version`` alone, so every
    skill deployed to every target)."""
    world = lifecycle_world
    use_registry(world)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {})["apm"] = [dict(_ID_ENTRY)]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    assert driver.run(world, ["install"]).returncode == 0

    result = driver.run(world, ["install", *args])

    assert result.returncode == 0, _text(result)
    assert _declared(world) == expected, _text(result)
