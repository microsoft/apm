"""The team lockfile records only the team's harnesses (Refs #5955, verdict D2 + T1).

apm.yml ``targets:`` is the team set. A developer's own harnesses never enter
``apm.lock.yaml``; ``targets:`` absent means "not declared yet" and says how to
declare it; ``targets: []`` means the team commits no harness files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team(world: TeamWorld, targets: str | None, *, marker: str = "CLAUDE.md") -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(marker, "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    declared = "" if targets is None else f"targets: {targets}\n"
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{declared}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    return ana


def _evidence(who: str, result) -> tuple:
    return (
        who,
        result.command[-3:],
        result.returncode,
        result.stdout[-1500:],
        result.stderr[-800:],
    )


def test_a_one_off_target_never_enters_the_team_lock(tmp_path: Path) -> None:
    """Declared mode: a harness outside apm.yml targets: is refused before any write,
    naming how to add it, and the team lockfile keeps its bytes (no orphaned outputs)."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    setup = ana.apm("install")
    assert setup.returncode == 0, _evidence("ana", setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    lock_before, before = world.lock_bytes(bob), bob.snapshot()

    result = bob.apm("install", "--target", "cursor")

    args = _evidence("bob", result)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.snapshot() == before, args
    output = result.stdout + result.stderr
    assert result.returncode != 0, args
    assert "not a team target" in output and "apm targets add cursor" in output, args


def test_a_declared_target_given_by_flag_installs_and_locks(tmp_path: Path) -> None:
    """Negative control: --target naming a declared team target installs and locks it."""
    ana = _team(TeamWorld(tmp_path), "[claude, copilot]")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert ".claude/skills/review" in lock, args


_UNDECLARED = KnownFailure(
    "#5955",
    "an install without targets: does not say the team set is undeclared",
    r"no hint to declare",
    kind="deferred-design",
)


@_UNDECLARED.mark()
def test_undeclared_targets_say_how_to_declare_them(tmp_path: Path) -> None:
    ana = _team(TeamWorld(tmp_path), None)

    result = ana.apm("install")

    assert result.returncode == 0, _evidence("ana", result)
    output = result.stdout + result.stderr
    assert "not declared" in output and "apm targets add" in output, (
        f"no hint to declare the team targets: {_evidence('ana', result)}"
    )


_EMPTY = KnownFailure(
    "#5955",
    "targets: [] is not a team that commits no harness files",
    r"empty team set",
    kind="deferred-design",
)


@_EMPTY.mark()
def test_an_empty_target_list_deploys_nothing_and_says_so(tmp_path: Path) -> None:
    ana = _team(TeamWorld(tmp_path), "[]")
    before = ana.snapshot()

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team set refused: {args}"
    oracles.no_foreign_harness_writes(before, ana.snapshot(), own=[], team=[], args=args)
    assert "no harness" in (result.stdout + result.stderr), f"empty team set not named: {args}"
