"""A declared team drops a non-last harness while a teammate's committed edit sits in it.

The S companion of journey J09 steps 9-17 (G10, #6979 J2 S8): the team declares
``targets: [claude, copilot]``, a teammate commits an edit of the deployed claude
skill, and claude leaves the team. Each actor is a TeamWorld clone with its own HOME.
The edited copy is the team's now, never APM's: the lock stops recording it, and a
fresh CI clone's ``--frozen`` converges, including from a lock an earlier APM wrote.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I1", "P-INV-I5", "P-INV-I7"),
]

LIVE = "team-s8/live"
_SKILL = ".claude/skills/live/SKILL.md"
_TEAM_NOTE = "Team note: run the linter first.\n"


def _md(front: str, body: str) -> str:
    return f"---\n{front}---\n{body}\n"


def _publish(world: TeamWorld) -> None:
    tree = world.root / "src-live"
    files = {
        "apm.yml": "name: live\nversion: 1.0.0\n",
        ".apm/skills/live/SKILL.md": _md("name: live\ndescription: live\n", "v1"),
        ".apm/instructions/live.instructions.md": _md("applyTo: '**'\n", "live v1"),
    }
    for relative, text in files.items():
        path = tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    world.base.services.publish(LIVE, tree, tag=None)


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command[-4:],
        result.returncode,
        result.stdout[-2500:],
        result.stderr[-800:],
    )


def _lock(dev: Dev) -> str:
    return (dev.project / "apm.lock.yaml").read_text(encoding="utf-8")


def _team_with_an_edited_claude_skill(tmp_path: Path, lifecycle_world) -> tuple[TeamWorld, Dev]:
    """ana's team deploys claude and copilot; bob commits an edit of the claude skill."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _publish(world)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - {LIVE}#main\n"
        "    - {git: lifecycle/p-exec, ref: v1.0.0, targets: [claude]}\n",
    )
    result = ana.apm("install")
    assert result.returncode == 0 and (ana.project / _SKILL).is_file(), _args(ana, result)
    ana.commit_push("team: claude and copilot")
    bob = world.dev("bob")
    (bob.project / _SKILL).write_text(
        (bob.project / _SKILL).read_text(encoding="utf-8") + _TEAM_NOTE, encoding="utf-8"
    )
    bob.commit_push("team: tune the live skill")
    ana.pull()
    return world, ana


def test_dropping_a_harness_releases_the_edited_copy_from_the_lock(
    tmp_path: Path, lifecycle_world
) -> None:
    """The install that drops claude keeps the edited skill, names it once, and the lock
    no longer records it; a fresh CI clone's ``--frozen`` then passes (#6979 S8 a, b)."""
    world, ana = _team_with_an_edited_claude_skill(tmp_path, lifecycle_world)
    assert ana.apm("targets", "remove", "claude").returncode == 0

    result = ana.apm("install")

    args = _args(ana, result)
    assert result.returncode == 0, args
    assert _TEAM_NOTE in (ana.project / _SKILL).read_text(encoding="utf-8"), args
    assert len([line for line in result.stdout.splitlines() if _SKILL in line]) == 1, args
    assert ".claude/skills" not in _lock(ana), (_lock(ana), args)
    for hooks in (".claude/settings.json", ".claude/apm-hooks.json"):
        assert f"Disabled APM's hooks in {hooks}" in result.stdout, args
    ana.commit_push("team: copilot only")
    ci = world.ci("ci")
    frozen = ci.apm("install", "--frozen")
    assert frozen.returncode == 0, _args(ci, frozen)


def test_a_stale_lock_recording_a_dropped_harness_converges_with_the_printed_remedy(
    tmp_path: Path, lifecycle_world
) -> None:
    """A lock that still records the dropped harness (committed after ``apm targets
    remove`` alone, or by an earlier APM) fails ``--frozen`` with a remedy; running that
    remedy retires the rows, keeps the edited copy, and the next ``--frozen`` passes
    (#6979 S8 c). Before the fix the remedy printed "No changes" and CI stayed red."""
    world, ana = _team_with_an_edited_claude_skill(tmp_path, lifecycle_world)
    assert ana.apm("targets", "remove", "claude").returncode == 0
    ana.commit_push("team: drop claude (lock not regenerated)")
    ci = world.ci("ci")

    refused = ci.apm("install", "--frozen")
    remedy = ci.apm("install", "--no-frozen")
    frozen = ci.apm("install", "--frozen")

    assert refused.returncode == 1, _args(ci, refused)
    assert "apm install --no-frozen" in refused.stdout + refused.stderr, _args(ci, refused)
    assert remedy.returncode == 0, _args(ci, remedy)
    assert "No changes" not in remedy.stdout, _args(ci, remedy)
    assert ".claude/" not in _lock(ci), (_lock(ci), _args(ci, remedy))
    assert _TEAM_NOTE in (ci.project / _SKILL).read_text(encoding="utf-8"), _args(ci, remedy)
    assert frozen.returncode == 0, ("the printed remedy did not converge", _args(ci, frozen))
