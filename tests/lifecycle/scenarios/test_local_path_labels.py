"""CI text output never prints an absolute local or replacement path (#6518).

PROMISE: P-INV-I6 -- in CI, the human-readable output of `apm outdated` (the
replacement column and the verbose Replacement line), `apm install` and `apm
update` (the Replacement notice) shows a local replacement path in the safe
form the JSON output uses, never the absolute path; outside CI the text is
unchanged (source: issue #6518 record 7727233263).
CELL: OP={outdated, install, update} SRC=local-replacement SCOPE=project
GATE=policy-allow NET=offline ENV={CI, not-CI}.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I6"),
]

_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)
_SPEC = "lifecycle/p-skill#v1.0.0"
_PLACEHOLDER = "[local-path]"
# A home folder with a space, as Daniel's reproduction on #6518.
_SPELLINGS = ("absolute", "home")


def _replaced(world: World, spelling: str) -> str:
    """Declare p-skill, replaced by a local copy under a spaced folder in HOME."""
    use_policy(world, "allow")
    factory = LocalPackageFactory(world.home / "Client One")
    package = factory.create("basetool", version="1.0.0")
    factory.add_skill(package, "basetool", "---\nname: basetool\ndescription: b.\n---\n\nUse.\n")
    path = str(package.root) if spelling == "absolute" else "~/Client One/basetool"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("executables", None)
    data["$schema"] = _SCHEMA
    data.setdefault("dependencies", {})["apm"] = [_SPEC]
    data["replace"] = [
        {"for": {"git": "https://github.com/lifecycle/p-skill.git"}, "with": {"path": path}}
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    first = driver.run(world, ["install"])
    assert first.returncode == 0, (first.stdout, first.stderr)
    return path


def _in_ci(world: World) -> World:
    return replace(world, env={**world.env, "CI": "true"})


def _leaks(world: World, path: str, text: str) -> list[str]:
    """Every spelling of the replacement folder that would expose the user's layout."""
    absolute = str(world.home / "Client One" / "basetool")
    # The full path, any parent folder and the home folder (the user's name).
    shapes = (absolute, path, str(world.home), "Client One", world.home.name + "/")
    return [shape for shape in shapes if shape in text]


@pytest.mark.parametrize("spelling", _SPELLINGS)
@pytest.mark.parametrize(
    "argv",
    [("outdated",), ("outdated", "--verbose"), ("install",), ("update", "--yes")],
    ids=["outdated", "outdated-verbose", "install", "update"],
)
def test_ci_text_output_shows_a_local_replacement_as_a_local_path_label(
    lifecycle_world: World, spelling: str, argv: tuple[str, ...]
) -> None:
    world = lifecycle_world
    path = _replaced(world, spelling)

    result = driver.run(_in_ci(world), list(argv))

    text = result.stdout + result.stderr
    assert _leaks(world, path, text) == [], text
    assert f"{_PLACEHOLDER} basetool" in text, text


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_outside_ci_the_replacement_notice_keeps_today_s_path(
    lifecycle_world: World, spelling: str
) -> None:
    world = lifecycle_world
    _replaced(world, spelling)
    env = {k: v for k, v in world.env.items() if k != "CI"}

    result = driver.run(replace(world, env=env), ["install"])

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _PLACEHOLDER not in result.stdout, result.stdout
    assert "Replacement: " in result.stdout and "Client One" in result.stdout, result.stdout


def test_a_remote_replacement_reads_the_same_in_ci(lifecycle_world: World) -> None:
    """Control: a git replacement is no local path; CI prints it as written."""
    world = lifecycle_world
    use_policy(world, "allow")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("executables", None)
    data["$schema"] = _SCHEMA
    data.setdefault("dependencies", {})["apm"] = ["lifecycle/p-lsp#v1.0.0"]
    data["replace"] = [
        {
            "for": {"git": "https://github.com/lifecycle/p-lsp.git"},
            "with": {"git": "https://github.com/lifecycle/p-skill.git", "ref": "v1.0.0"},
        }
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    env = {k: v for k, v in world.env.items() if k != "CI"}
    outside = driver.run(replace(world, env=env), ["install"])
    assert outside.returncode == 0, (outside.stdout, outside.stderr)

    inside = driver.run(_in_ci(world), ["install"])

    assert inside.returncode == 0, (inside.stdout, inside.stderr)
    notice = [line for line in outside.stdout.splitlines() if "Replacement: " in line]
    assert notice and notice == [
        line for line in inside.stdout.splitlines() if "Replacement: " in line
    ], (outside.stdout, inside.stdout)
    assert _PLACEHOLDER not in inside.stdout, inside.stdout
