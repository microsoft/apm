"""A declared team drops a non-last harness while a teammate's committed edit sits in it.

The S companion of journey J09 steps 9-17 (G10, #6979 J2 S8): the team declares
``targets: [claude, copilot]``, a teammate commits an edit of the deployed claude
skill, and claude leaves the team. Each actor is a TeamWorld clone with its own HOME.
The edited copy is the team's now, never APM's: the lock stops recording it, and a
fresh CI clone's ``--frozen`` converges, including from a lock an earlier APM wrote.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from apm_cli.core.remediation import KEPT_FILE_RESTORE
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


# printed_remedy_converges x TEAM_SHAPE (S79): a team drops claude while an edited claude
# skill copy stays; a personal --target run follows every remedy it prints, once, and the
# line never comes back. "empty" is the declared empty team (targets: []).
_TEAM_SHAPES = {
    "explicit": ("targets: [claude, cursor]\n", "targets: [cursor]\n"),
    "empty": ("targets: [claude]\n", "targets: []\n"),
    "omitted": ("targets: [claude]\n", ""),
}
_REMEDY = "Run 'apm "
# The kept-edit restore advice, matched by KEPT_FILE_RESTORE's own fragments (#6979).
_RESTORE = re.compile(
    rf"Kept (\S+): [^.]*\. {re.escape(KEPT_FILE_RESTORE.before or '')}, then run "
    rf"'(apm [^']+)' to {re.escape(KEPT_FILE_RESTORE.fixes_promise)}",
    re.IGNORECASE,
)


def _remedies(result) -> list[str]:
    """The apm command lines *result* prints as a remedy ("Run 'apm ...'")."""
    out = result.stdout + result.stderr
    return [part.split("'", 1)[0] for part in out.split(_REMEDY)[1:]]


def _restores(result) -> list[tuple[str, str]]:
    """Each kept copy *result* names with the command that restores it once moved aside."""
    out = " ".join((result.stdout + result.stderr).split())
    return [(match.group(1), match.group(2)) for match in _RESTORE.finditer(out)]


@pytest.mark.parametrize("shape", ["empty", "explicit", "omitted"])
def test_a_personal_run_beside_a_dropped_harness_edit_prints_a_remedy_that_converges(
    tmp_path: Path, lifecycle_world, shape: str
) -> None:
    before, after = _TEAM_SHAPES[shape]
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _publish(world)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    deps = f"dependencies:\n  apm:\n    - {LIVE}#main\n"
    ana.write("apm.yml", f"name: team\nversion: 1.0.0\n{before}{deps}")
    assert ana.apm("install").returncode == 0
    skill = ana.project / _SKILL
    deployed = skill.read_bytes()
    skill.write_text(skill.read_text(encoding="utf-8") + _TEAM_NOTE, encoding="utf-8")
    edited = skill.read_bytes()
    ana.commit_push("team: claude, edited skill")
    ana.write("apm.yml", f"name: team\nversion: 1.0.0\n{after}{deps}")
    ana.commit_push("team: claude leaves")

    first = ana.apm("install", "--target", "copilot")
    assert first.returncode == 0, _args(ana, first)
    printed, restores = _remedies(first), _restores(first)
    if shape == "omitted":
        # Without targets: the run is a narrowed one, so the edited copy is named with
        # a remedy; an unparsed remedy must fail here, never pass the loop vacuously.
        assert printed or restores, ("no remedy parsed", _args(ana, first))
    for remedy in printed:
        followed = ana.apm(*remedy.split())
        assert followed.returncode == 0, _args(ana, followed)
    aside = tmp_path / "aside"
    for kept, command in restores:
        aside.mkdir(exist_ok=True)
        (ana.project / kept).rename(aside / Path(kept).name)
        followed = ana.apm(*shlex.split(command)[1:])
        assert followed.returncode == 0, _args(ana, followed)
    again = ana.apm("install", "--target", "copilot")

    args = _args(ana, again)
    assert again.returncode == 0, args
    recurring = sorted(set(printed) & set(_remedies(again)))
    assert not recurring, ("a followed remedy is printed again", recurring, args)
    named_again = sorted({kept for kept, _ in restores} & {kept for kept, _ in _restores(again)})
    assert not named_again, ("a followed restore is printed again", named_again, args)
    if restores:
        assert skill.read_bytes() == deployed, ("the restore did not redeploy the copy", args)
        assert (aside / "live" / "SKILL.md").read_bytes() == edited, args
    else:
        assert skill.read_bytes() == edited, args
