"""An edited personal file APM wrote is the developer's edit, never a foreign file (G4).

Bob deploys the team's packages to his own Claude Code (a personal harness) and edits
one personal copy. A teammate then drops another package. The edited file is kept per
file: the rest of bob's harness still deploys and retires, every retired file is
named, and an uninstall retires only the package it removes.
"""

from __future__ import annotations

import json

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_REVIEW = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_LIVE = "---\nname: live\ndescription: Live\n---\nGo live.\n"
_RULE = '---\napplyTo: "**"\ndescription: live\n---\n\nShip it.\n'
_EDITED = ".claude/skills/review/SKILL.md"
_LIVE_PERSONAL = (".claude/rules/live.md", ".claude/skills/live/SKILL.md")


def _args(dev: Dev, result) -> tuple:
    return (dev.name, *result.command[-2:], result.returncode, result.stdout, result.stderr)


def _receipt(dev: Dev) -> dict[str, str]:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    files = json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
    return {path: entry.get("sha256", "") for path, entry in files.items()}


def _excluded(dev: Dev) -> set[str]:
    text = (dev.project / ".git" / "info" / "exclude").read_text("utf-8")
    return {line.lstrip("/") for line in text.splitlines()}


def _team(world: TeamWorld) -> Dev:
    """Ana's copilot team installs review and live (a skill plus an instruction)."""
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _REVIEW)
    ana.write("packages/live/apm.yml", "name: live\nversion: 1.0.0\n")
    ana.write("packages/live/.apm/skills/live/SKILL.md", _LIVE)
    ana.write("packages/live/.apm/instructions/live.instructions.md", _RULE)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n    - path: ./packages/live\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team: copilot with review and live")
    return ana


@pytest.mark.parametrize("next_step", ["install", "uninstall"])
def test_an_edited_personal_file_is_kept_alone_and_each_retired_file_is_named(
    tmp_path, next_step: str
) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    assert {_EDITED, *_LIVE_PERSONAL} <= set(_receipt(bob)), _args(bob, first)
    edited = (bob.project / _EDITED).read_bytes() + b"\nMy personal review note.\n"
    (bob.project / _EDITED).write_bytes(edited)
    recorded = _receipt(bob)[_EDITED]
    manifest = (ana.project / "apm.yml").read_text("utf-8")
    ana.write("apm.yml", manifest.replace("    - path: ./packages/live\n", ""))
    drop = ana.apm("install")
    assert drop.returncode == 0, _args(ana, drop)
    ana.commit_push("team: drop live")
    bob.pull()

    if next_step == "install":
        result = bob.apm("install")
        args = _args(bob, result)
        output = result.stdout + result.stderr
        assert result.returncode == 0, args
        # The edit withholds only itself: no harness-wide withhold, no false claim that
        # APM never wrote the file, no remedy that changes the team's targets.
        for wrong in ("Not deploying your claude", "APM did not write", "apm targets add"):
            assert wrong not in output, (wrong, args)
        assert "No changes" not in output, args
        # Live's personal copies retire, and one line names each of them.
        assert not any((bob.project / path).exists() for path in _LIVE_PERSONAL), args
        named = [ln for ln in result.stdout.splitlines() if "Removed 2 personal files" in ln]
        assert len(named) == 1 and all(p in named[0] for p in _LIVE_PERSONAL), args
        assert (bob.project / ".claude/skills/review/SKILL.md").read_bytes() == edited, args
    else:
        # Bob uninstalls review before any install: live's dead entries are not this
        # command's; the next install names and retires them.
        result = bob.apm("uninstall", "./packages/review")
        args = _args(bob, result)
        assert result.returncode == 0, args
        assert all((bob.project / path).is_file() for path in _LIVE_PERSONAL), args
        assert set(_LIVE_PERSONAL) <= set(_receipt(bob)), args
        assert not any(p in result.stdout + result.stderr for p in _LIVE_PERSONAL), args
        kept = [ln for ln in result.stdout.splitlines() if f"edited personal file {_EDITED}" in ln]
        assert len(kept) == 1, args
    # The kept edit keeps its bytes, its receipt row and its exclude line, so git
    # never shares it.
    assert (bob.project / _EDITED).read_bytes() == edited, args
    assert _receipt(bob).get(_EDITED) == recorded, args
    assert _EDITED in _excluded(bob), args
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout
    assert ".claude/" not in status, (status, args)
