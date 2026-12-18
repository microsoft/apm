"""The CI/frozen team-only gate keeps its boundaries (#6608 review, family B).

Run as the CI runner (``CI=true``), the runner's own environment:

* outside a git checkout the overlay is off, so an explicit ``--target`` deploys with
  the semantics main has, never refused as a personal harness;
* inside a checkout an explicit out-of-team ``--target`` is honoured (QL's :634
  ruling): deployed, apm.lock.yaml unchanged;
* a target with no project-scope deployment (copilot-cowork) is never treated as a
  personal harness: the targets phase's ``requires --global`` error stands, and no
  ``apm targets add`` remedy is offered for it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _args(dev: Dev, result) -> tuple:
    return (dev.name, result.returncode, result.stdout[-3000:], result.stderr[-3000:])


def _team(world: TeamWorld) -> None:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")


def _ci_without_lock(world: TeamWorld) -> Dev:
    """The CI runner on a checkout with no apm.lock.yaml, so CI resolves (not --frozen)."""
    ci = world.ci()
    (ci.project / "apm.lock.yaml").unlink()
    return ci


def test_outside_git_ci_keeps_the_legacy_target_deploy(tmp_path: Path) -> None:
    """D1: a CI run outside a git checkout deploys an explicit --target as on main."""
    world = TeamWorld(tmp_path)
    _team(world)
    ci = _ci_without_lock(world)
    shutil.rmtree(ci.project / ".git")

    result = ci.apm("install", "--target", "cursor")

    args = _args(ci, result)
    assert result.returncode == 0, args
    assert "not a team target" not in result.stdout + result.stderr, args
    assert (ci.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args


def test_in_a_checkout_ci_honours_an_explicit_out_of_team_target(tmp_path: Path) -> None:
    """Inside a checkout CI honours an explicit out-of-team --target (QL's :634 ruling):
    the harness is deployed and the team's apm.lock.yaml is not rewritten for it."""
    world = TeamWorld(tmp_path)
    _team(world)
    ci = world.ci()
    lock = (ci.project / "apm.lock.yaml").read_bytes()

    result = ci.apm("install", "--target", "cursor")

    args = _args(ci, result)
    assert result.returncode == 0, args
    assert "not a team target of this project" not in result.stdout + result.stderr, args
    assert (ci.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
    assert (ci.project / "apm.lock.yaml").read_bytes() == lock, args


def test_a_user_scope_only_target_keeps_its_scope_error_under_ci(tmp_path: Path) -> None:
    """D2: copilot-cowork has no project-scope deployment, so in a checkout under CI the
    targets phase's 'requires --global' error stands and no 'apm targets add' remedy is
    offered for it."""
    world = TeamWorld(tmp_path)
    _team(world)
    ci = _ci_without_lock(world)
    enabled = ci.apm("experimental", "enable", "copilot-cowork")
    assert enabled.returncode == 0, _args(ci, enabled)

    result = ci.apm("install", "--target", "copilot-cowork")

    output = result.stdout + result.stderr
    args = _args(ci, result)
    assert result.returncode == 1, args
    assert "requires --global" in output, args
    assert "apm targets add" not in output, args
