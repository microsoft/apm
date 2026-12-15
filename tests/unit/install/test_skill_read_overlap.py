"""The skill read-overlap notice under a HOME whose own path holds ``skills`` (#6254)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.skill_read_overlap import OVERLAP_PREFIX, skill_read_overlap

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]

_DEPLOYED = (".agents/skills/demo/SKILL.md", ".claude/skills/demo/SKILL.md")


@pytest.mark.parametrize("home_parts", [("alice",), ("skills", "alice")], ids=["plain", "skills"])
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_a_harness_reading_a_skill_twice_is_named_under_any_home(
    tmp_path: Path, home_parts: tuple[str, ...], absolute: bool
) -> None:
    home = tmp_path.joinpath(*home_parts)
    for entry in _DEPLOYED:
        (home / entry).parent.mkdir(parents=True)
        (home / entry).write_text("# demo\n", encoding="utf-8")
    entries = [str(home / entry) if absolute else entry for entry in _DEPLOYED]

    line = skill_read_overlap(entries, ("cursor",), root=home, home=home, env={}, platform="linux")

    assert line == OVERLAP_PREFIX + "cursor (~/.agents/skills, ~/.claude/skills)"
