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


_TRIAGE = ".claude/skills/triage/SKILL.md"


def _rolled_back_team(tmp_path: Path):
    """Ana's team commits its deployed skills, upgrades (adding triage), commits, then
    rolls the package source and the lock back: the tracked triage copy stays on disk,
    recorded by no lock."""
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
    ana.write("packages/kit/.apm/skills/triage/SKILL.md", _skill("triage"))
    upgrade = ana.apm("install")
    assert upgrade.returncode == 0 and (ana.project / _TRIAGE).is_file(), _args(upgrade)
    ana.commit_push("upgrade")
    assert ana.git("ls-files", "--error-unmatch", _TRIAGE).returncode == 0
    shutil.rmtree(ana.project / "packages" / "kit" / ".apm" / "skills" / "triage")
    ana.git("checkout", "HEAD~1", "--", "apm.lock.yaml")
    return ana


def test_a_rollback_retires_a_committed_team_skill_the_restored_lock_drops(
    tmp_path: Path,
) -> None:
    ana = _rolled_back_team(tmp_path)
    triage = ana.project / _TRIAGE
    review = ana.project / ".claude" / "skills" / "review" / "SKILL.md"

    result = ana.apm("install")

    args = _args(result)
    assert result.returncode == 0, args
    assert not triage.exists(), args
    assert review.read_text(encoding="utf-8") == _skill("review"), args


def test_install_and_both_gates_agree_on_a_tracked_team_orphan(tmp_path: Path) -> None:
    # QL (I3): the gates and install share one veto. Before the install both gates
    # report the tracked team orphan as a leftover; after it, it is retired and
    # neither gate names it.
    ana = _rolled_back_team(tmp_path)
    triage = ana.project / _TRIAGE
    audit_before = ana.apm("audit", "--ci")
    frozen_before = ana.apm("install", "--frozen")
    assert triage.is_file(), _args(frozen_before)

    result = ana.apm("install")
    audit_after = ana.apm("audit", "--ci")
    frozen_after = ana.apm("install", "--frozen")

    runs = [audit_before, frozen_before, result, audit_after, frozen_after]
    args = tuple(_args(run) for run in runs)
    before = [run.stdout + run.stderr for run in (audit_before, frozen_before)]
    assert audit_before.returncode != 0 and _TRIAGE in before[0], args
    assert frozen_before.returncode != 0 and f"orphaned: {_TRIAGE}" in before[1], args
    assert result.returncode == 0 and not triage.exists(), args
    after = [run.stdout + run.stderr for run in (audit_after, frozen_after)]
    assert audit_after.returncode == 0 and frozen_after.returncode == 0, args
    assert all(_TRIAGE not in text for text in after), args


@pytest.mark.parametrize(
    "then", ["once", "reinstall", "harness-removed", "harness-removed-replays"]
)
def test_a_personal_output_force_added_to_git_is_still_kept(tmp_path: Path, then: str) -> None:
    # Negative control (8eXZ): Bob's cursor-only skill in .agents/skills is his personal
    # output; force-added to git it is the team's, never retired, however many installs
    # follow and after Bob drops cursor (Copilot on #6886: the claim survives personal
    # retirement). [harness-removed] is the red-first case; [once] and [reinstall] are
    # controls. The team declares claude only: a team harness that read .agents (copilot)
    # would withhold the personal copy before any write (shared roots, #6612 FYmfb, pinned
    # by test_team_overlay.py::test_a_personal_only_skill_never_lands_on_the_teams_shared_root).
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _skill("review"))
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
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

    steps = {
        "once": [()],
        "reinstall": [(), ()],
        "harness-removed": [("targets", "remove", "cursor", "--local"), ()],
        "harness-removed-replays": [("targets", "remove", "cursor", "--local"), (), ()],
    }
    bob.env["APM_INSTALL_FAST_PATH"] = "trace"

    runs = [bob.apm(*(step or ("install",))) for step in steps[then]]

    args = (_args(first), *(_args(run) for run in runs))
    assert all(run.returncode == 0 for run in runs), args
    assert solo.read_text(encoding="utf-8") == _skill("solo"), args
    assert bob.git("ls-files", "--error-unmatch", ".agents/skills/solo/SKILL.md").returncode == 0
    if then == "harness-removed-replays":
        # The adopted file's claim is not pending personal work: once cursor is
        # retired, the next install replays fast (Copilot on #6923).
        assert "full run (personal harness set changed)" not in runs[-1].stderr, args


@pytest.mark.parametrize("history", ["replaced-then-restored", "untracked-control"])
def test_a_personal_copy_git_replaced_then_restored_is_never_deleted_as_apms(
    tmp_path: Path, history: str
) -> None:
    # Copilot on #6923 (receipt_orphans:474, QL-routed to #6934): git replaces Bob's personal
    # copy with a file the team commits, so APM drops his receipt; the deployment record
    # must go in the same handoff. When git later restores the bytes APM first wrote and
    # the team drops the package, the team's tracked file is never deleted as APM's.
    # Negative control: an APM-owned, untracked personal copy is still retired.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _skill("review"))
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    team = "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
    ana.write("apm.yml", team + "    - path: ./packages/kit\n    - path: ./packages/solo\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    rel = ".agents/skills/solo/SKILL.md"
    solo = bob.project / rel
    assert first.returncode == 0 and solo.is_file(), _args(first)
    original = solo.read_text(encoding="utf-8")
    runs = [first]
    if history == "replaced-then-restored":
        ana.write(rel, "---\nname: solo\ndescription: Team\n---\nThe team's own solo.\n")
        ana.commit_push("the team commits its own solo skill at that path")
        bob.pull()
        runs.append(bob.apm("install"))  # names the replacement; the receipt goes
        ana.write(rel, original)  # git restores the bytes APM first wrote
    ana.write("apm.yml", team + "    - path: ./packages/kit\n")
    ana.commit_push("the team drops solo")
    bob.pull()

    final = bob.apm("install")

    args = tuple(_args(run) for run in (*runs, final))
    assert all(run.returncode == 0 for run in (*runs, final)), args
    if history == "untracked-control":
        assert not solo.exists(), args
        return
    assert solo.is_file() and solo.read_text(encoding="utf-8") == original, args
    assert bob.git("ls-files", "--error-unmatch", rel).returncode == 0, args


def test_a_force_added_personal_output_is_no_cleanup_work_once_the_team_drops_it(
    tmp_path: Path,
) -> None:
    # Copilot on #6923 (receipt_orphans:390): Bob's force-added personal output still
    # holds the bytes APM wrote (held), but cleanup vetoes it (J29). Once the team drops
    # its only dependency, an install for Bob's own target has no cleanup work: the
    # preview never advertises one (it did: red at 142253da), and the install keeps the
    # file, tracked.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    team = "name: team\nversion: 1.0.0\ntargets: [claude]\n"
    ana.write("apm.yml", team + "dependencies:\n  apm:\n    - path: ./packages/solo\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    rel = ".agents/skills/solo/SKILL.md"
    solo = bob.project / rel
    assert first.returncode == 0 and solo.is_file(), _args(first)
    bob.git("add", "-f", rel)
    ana.write("apm.yml", team + "dependencies:\n  apm: []\n")
    ana.commit_push("the team drops its only dependency")
    bob.pull()
    converged = bob.apm("install")

    preview = bob.apm("install", "--dry-run", "--target", "cursor")
    installed = bob.apm("install", "--target", "cursor")

    args = (_args(first), _args(converged), _args(preview), _args(installed))
    assert converged.returncode == preview.returncode == installed.returncode == 0, args
    assert "Run without --dry-run to apply" not in preview.stdout + preview.stderr, args
    assert "No changes" in installed.stdout + installed.stderr, args
    assert solo.read_text(encoding="utf-8") == _skill("solo"), args
    assert bob.git("ls-files", "--error-unmatch", rel).returncode == 0, args
