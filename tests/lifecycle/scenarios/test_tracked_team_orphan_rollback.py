"""A rollback retires a committed team skill the restored lock no longer records (I1).

PROMISE: P-INV-I1 -- an unedited file APM deployed for the team, that no current
lock entry claims, is retired on the next install, whether or not git tracks it.
CELL: OP=install SRC=local PRIM=skill SCOPE=project LOCK=restored-from-git
GIT=deployed-files-committed

The PR-lane form of journey J29 (upgrade, commit, roll back apm.yml and the lock
from git): the team commits its deployed skills, so the dropped skill is tracked.
A tracked file stays only when a personal writer receipted it (a personal output
force-added to git is the team's then; #6608 8eXZ).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1"),
]


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name.title()}\n---\n{name.title()} the change.\n"


def _args(result) -> tuple:
    return (*result.command[-2:], result.returncode, result.stdout[-4000:], result.stderr[-4000:])


def test_a_rollback_retires_a_committed_team_skill_the_restored_lock_drops(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _skill("review"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )
    base = ana.apm("install")
    assert base.returncode == 0, _args(base)
    ana.commit_push("base")
    # The upgrade adds a skill; its deployed copy is committed with the lock.
    ana.write("packages/kit/.apm/skills/triage/SKILL.md", _skill("triage"))
    upgrade = ana.apm("install")
    assert upgrade.returncode == 0, _args(upgrade)
    triage = ana.project / ".claude" / "skills" / "triage" / "SKILL.md"
    review = ana.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert triage.is_file(), _args(upgrade)
    ana.commit_push("upgrade")
    assert ana.git("ls-files", "--error-unmatch", ".claude/skills/triage/SKILL.md").returncode == 0
    # Roll back: the package source and the lock return to the base; the tracked
    # deployed copy stays on disk, recorded by no lock.
    shutil.rmtree(ana.project / "packages" / "kit" / ".apm" / "skills" / "triage")
    ana.git("checkout", "HEAD~1", "--", "apm.lock.yaml")

    result = ana.apm("install")

    args = _args(result)
    assert result.returncode == 0, args
    assert not triage.exists(), args
    assert review.read_text(encoding="utf-8") == _skill("review"), args


def test_a_personal_output_force_added_to_git_is_still_kept(tmp_path: Path) -> None:
    # Negative control (8eXZ): Bob's cursor-only skill on the shared .agents/skills
    # root is his personal output; force-added to git it is the team's, never retired.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _skill("review"))
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n    - path: ./packages/solo\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert first.returncode == 0 and solo.is_file(), _args(first)
    bob.git("add", "-f", ".agents/skills/solo/SKILL.md")

    result = bob.apm("install")

    args = (_args(first), _args(result))
    assert result.returncode == 0, args
    assert solo.read_text(encoding="utf-8") == _skill("solo"), args
    assert bob.git("ls-files", "--error-unmatch", ".agents/skills/solo/SKILL.md").returncode == 0
