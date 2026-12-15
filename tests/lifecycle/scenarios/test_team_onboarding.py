"""Team onboarding through the real CLI: a teammate on another harness joins (Refs #5955).

Ana (Claude Code) sets up the shared project and pushes it with its lockfile.
Bob, whose machine has only Gemini CLI (which reads neither .claude/ nor CLAUDE.md), clones it and runs ``apm install``. The
team oracles hold after his first command: the team lockfile is untouched,
nothing the team committed is deleted, no harness folder outside his own and
the team's is written, his personal outputs stay out of git, and his own
harness can read the team's skill.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

# Today a project marker for one harness selects only that harness, so a teammate
# whose machine runs another harness gets nothing his harness reads.
_ONBOARDING = KnownFailure(
    "#5955",
    "a teammate's own harness gets no team skill",
    r"gemini has no review/SKILL\.md",
    kind="deferred-design",
)
_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team_project(world: TeamWorld):
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


@_ONBOARDING.mark()
def test_a_teammate_on_another_harness_onboards(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="gemini")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = driver.run(bob, ("install",))

    args = ("bob", *result.command[-1:], result.returncode, result.stdout[-1500:])
    assert result.returncode == 0, args
    after = bob.snapshot()
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.no_cross_dev_deletes(bob, args=args)
    oracles.no_foreign_harness_writes(before, after, own=["gemini"], team=["claude"], args=args)
    oracles.no_personal_files(bob, ["gemini"], team=["claude"], args=args)
    oracles.harness_receives(bob, "gemini", ["review"], args=args)
