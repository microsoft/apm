"""`skill_subset` same-name notices follow the merged selection (#7728).

PROMISE: P-INV-I7 -- nothing is skipped silently: with a skill_subset, a
same-name conflict is reported only for a skill the merged selection
actually selects; an unselected conflict is not noise, and shrinking the
selection never adds a notice. Installed files and the exit code stay as
they are today.
CELL: OP=install SRC=local-path PRIM=skill SCOPE=project GATE=policy-allow
TGT=claude; two tier packages select from one toolbox with same-name
conflicts, one row per case in Daniel's #7728 table.
OWNER: src/apm_cli/integration/skill_discovery.py (conflict_messages).
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7"),
]

_SKILLS = ".claude/skills"


def _skill(root, relative: str) -> bytes:
    folder = root / relative
    folder.mkdir(parents=True)
    name = folder.name
    text = f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n"
    (folder / "SKILL.md").write_bytes(text.encode("ascii"))
    return text.encode("ascii")


def _tier(world: World, name: str, skills: list[str]) -> None:
    tier = world.project.parent / name
    tier.mkdir(exist_ok=True)
    listed = ", ".join(skills)
    (tier / "apm.yml").write_text(
        "name: " + name + "\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ../toolbox\n      skills: [" + listed + "]\n",
        encoding="ascii",
    )


def _world(world: World, eng: list[str], corp: list[str]) -> dict[str, bytes]:
    toolbox = world.project.parent / "toolbox"
    toolbox.mkdir()
    sources = {
        "hammer": _skill(toolbox, "skills/hammer"),
        "lint-whisperer": _skill(toolbox, "skills/lint-whisperer"),
    }
    # Normal de-duplication: an identical second copy of a selected skill.
    _skill(toolbox, ".claude/skills/hammer")
    # Two ambiguous names nobody has to select.
    _skill(toolbox, "skills/a/doc-weaver")
    _skill(toolbox, "skills/b/doc-weaver")
    _skill(toolbox, "skills/c/quill")
    _skill(toolbox, "skills/d/quill")
    _tier(world, "tier-eng", eng)
    _tier(world, "tier-corp", corp)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest["dependencies"] = {"apm": [{"path": "../tier-eng"}, {"path": "../tier-corp"}]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    use_policy(world, "allow")
    return sources


def _conflict_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if "appears more than once" in line]


def _dedup_info_lines(output: str) -> list[str]:
    return [
        line
        for line in output.splitlines()
        if "[i]" in line and "'hammer'" in line and "identical" in line
    ]


def _assert_installed(world: World, sources: dict[str, bytes]) -> None:
    deployed = sorted(p.name for p in (world.project / _SKILLS).iterdir())
    assert deployed == ["hammer", "lint-whisperer"]
    for name, expected in sources.items():
        actual = (world.project / _SKILLS / name / "SKILL.md").read_bytes()
        assert actual == expected  # byte-equal to the source skill


@pytest.mark.parametrize(
    ("eng", "corp", "notices"),
    [
        # Same valid skill selected by two tiers: 0 notices.
        (["hammer"], ["hammer", "lint-whisperer"], 0),
        # Ambiguous skill selected: exactly 1 [!], for that name only.
        (["hammer", "doc-weaver"], ["lint-whisperer"], 1),
        # Ambiguous skills unselected: 0 notices.
        (["hammer"], ["lint-whisperer"], 0),
    ],
    ids=["valid-two-tiers", "ambiguous-selected", "ambiguous-unselected"],
)
def test_skill_subset_conflict_notices_follow_the_selection(
    lifecycle_world: World, eng: list[str], corp: list[str], notices: int
) -> None:
    world = lifecycle_world
    sources = _world(world, eng, corp)

    result = driver.run(world, ("install",))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    lines = _conflict_lines(output)
    assert len(lines) == notices, output
    if notices:
        assert "[!]" in lines[0] and "'doc-weaver'" in lines[0], output
        assert "quill" not in output, output
    # Normal de-duplication of the identical hammer copy is [i], never [!].
    # The doc-weaver [!] remedy legitimately names --skill skills/hammer (the
    # kept selection), so only a [!] line about hammer itself would fail this.
    assert len(_dedup_info_lines(output)) == 1, output
    assert not any(
        "[!]" in line and ("'hammer'" in line or "identical" in line)
        for line in output.splitlines()
    ), output
    _assert_installed(world, sources)


def test_shrinking_the_selection_never_adds_a_notice(lifecycle_world: World) -> None:
    world = lifecycle_world
    sources = _world(world, ["hammer", "doc-weaver"], ["lint-whisperer"])

    first = driver.run(world, ("install",))
    assert first.returncode == 0, first.stdout + first.stderr
    before = len(_conflict_lines(first.stdout + first.stderr))
    assert before == 1, first.stdout + first.stderr
    _assert_installed(world, sources)

    _tier(world, "tier-eng", ["hammer"])
    second = driver.run(world, ("install",))
    output = second.stdout + second.stderr
    assert second.returncode == 0, output
    assert len(_conflict_lines(output)) <= before, output
    assert _conflict_lines(output) == [], output
    assert len(_dedup_info_lines(output)) == 1, output
    _assert_installed(world, sources)
