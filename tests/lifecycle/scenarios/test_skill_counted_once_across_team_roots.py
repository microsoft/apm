"""One bundle skill is counted once across team skill roots (#6973 review, J37).

PROMISE: P-INV-I9 -- no duplicate or noisy lines: a skill adopted unchanged in one
team root and newly written in another is announced once, as written, never also
counted as adopted (the line must not claim two skills for a one-skill package).
"""

from __future__ import annotations

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I9")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


@pytest.mark.parametrize("order", ["claude, copilot", "copilot, claude"])
def test_a_skill_adopted_in_one_team_root_and_written_in_another_counts_once(
    tmp_path, order: str
) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/skills/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{order}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )
    ana.write(".claude/skills/review/SKILL.md", _SKILL)  # adopted unchanged here

    result = ana.apm("install")

    out = result.stdout
    assert result.returncode == 0, out
    assert (ana.project / ".agents/skills/review/SKILL.md").read_text("utf-8") == _SKILL, out
    lines = [ln.strip() for ln in out.splitlines() if "skill(s)" in ln]
    assert lines == ["|-- 1 skill(s) integrated -> .agents/skills/, .claude/skills/"], out
