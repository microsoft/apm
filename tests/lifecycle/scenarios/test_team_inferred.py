"""Inferred team mode through the real CLI (team model v2, Refs #5955, #6612).

A shared project without apm.yml ``targets:`` still has a team: the harnesses
its committed apm.lock.yaml records plus those whose root marker git tracks.
A developer's ``apm config target`` is a personal default; it never replaces
that inferred team, so the team lockfile stays byte-stable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-LAW-team.upgrade_is_silent"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _undeclared_team_project(world: TeamWorld, *, commit_lock: bool = True) -> Dev:
    """Ana (Claude Code) shares a project with no ``targets:`` in apm.yml."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n" + ("" if commit_lock else "apm.lock.yaml\n"))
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


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-2:],
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def test_a_config_target_never_overrides_the_inferred_team(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "cursor")
    assert configured.returncode == 0, _args(bob, configured)
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args=args)
    output = f"{result.stdout}\n{result.stderr}"
    notices = [line for line in output.splitlines() if "Team harnesses inferred" in line]
    assert len(notices) == 1 and "claude" in notices[0], (notices, args)

    again = bob.apm("install")

    again_args = _args(bob, again)
    assert again.returncode == 0, again_args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=again_args)
    assert "Team harnesses inferred" not in again.stdout + again.stderr, again_args


def test_without_a_committed_lock_a_config_target_keeps_todays_selection(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world, commit_lock=False)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "cursor")
    assert configured.returncode == 0, _args(bob, configured)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert "Targets: cursor  (source: apm config target)" in result.stdout, args
    assert "Team harnesses inferred" not in result.stdout + result.stderr, args
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: cursor" in lock, args


def test_a_config_target_all_never_overrides_or_enters_the_inferred_team(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "all")
    assert configured.returncode == 0, _args(bob, configured)
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args=args)
    oracles.no_foreign_harness_writes(
        before, bob.snapshot(), own=["cursor"], team=["claude"], args=args
    )


def test_an_inferred_run_says_which_harness_is_the_teams_and_which_is_yours(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1, (selection, args)
    assert "claude from apm.lock.yaml (team)" in selection[0], (selection, args)
    assert "cursor yours" in selection[0] and "not in apm.lock.yaml" in selection[0], args
