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
        left = [ln for ln in result.stdout.splitlines() if "Left 2 personal files" in ln]
        assert len(left) == 1 and all(p in left[0] for p in _LIVE_PERSONAL), args
        kept = [ln for ln in result.stdout.splitlines() if f"edited personal file {_EDITED}" in ln]
        assert len(kept) == 1, args
        # QL (b): `apm list` shows the kept edit as the developer's, never an APM copy.
        listed = bob.apm("list")
        rows = [ln.split() for ln in listed.stdout.splitlines() if ln.split()[:1] == ["review"]]
        assert rows == [
            ["review", "skill", "project", "kept", "-", "(was", "./packages/review)"]
        ], _args(bob, listed)
        # The JSON view agrees and validates: status kept, not counted as APM's (#6972).
        from tests.lifecycle import list_oracle

        doc = list_oracle.document(bob.apm("list", "-f", "json"))
        assert doc["summary"]["copies"]["kept"] == 1, doc["summary"]
        assert list_oracle.summary(listed) == doc["summary"]["copies"], doc["summary"]
        flat = " ".join(listed.stdout.split())  # the console may wrap a long line
        assert (
            "[i] 1 edited file kept from a removed package (still excluded from git): "
            "delete it, or keep it as yours." in flat
        ), _args(bob, listed)
    # The kept edit keeps its bytes, its receipt row and its exclude line, so git
    # never shares it.
    assert (bob.project / _EDITED).read_bytes() == edited, args
    assert _receipt(bob).get(_EDITED) == recorded, args
    assert _EDITED in _excluded(bob), args
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout
    assert ".claude/" not in status, (status, args)


def _state_bytes(dev: Dev) -> dict[str, bytes]:
    """The clone's overlay state and this user's deployment ledger, byte for byte."""
    roots = (dev.project / ".git" / "apm", dev.home / ".apm" / "deployment-receipts")
    return {
        str(path): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_prune_after_a_pull_retires_a_dropped_packages_personal_files(tmp_path) -> None:
    # G9/J38: a teammate drops live and bob pulls (the lock row is already gone), then
    # runs only `apm prune`. The dead-owner set comes from the receipt vs the current
    # lock, so the dry run names live's personal files and prune retires the unedited
    # one, keeps the edited one and names both; the next install is a byte no-op.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    rule, skill = (bob.project / path for path in _LIVE_PERSONAL)
    edited = rule.read_bytes() + b"\nmine\n"
    rule.write_bytes(edited)
    manifest = (ana.project / "apm.yml").read_text("utf-8")
    ana.write("apm.yml", manifest.replace("    - path: ./packages/live\n", ""))
    drop = ana.apm("install")
    assert drop.returncode == 0, _args(ana, drop)
    ana.commit_push("team: drop live")
    bob.pull()

    preview = bob.apm("prune", "--dry-run")
    args = _args(bob, preview)
    assert preview.returncode == 0 and skill.is_file(), args
    assert f"retire personal file {_LIVE_PERSONAL[1]}" in preview.stdout, args
    assert f"keep your edited personal file {_LIVE_PERSONAL[0]}" in preview.stdout, args
    pruned = bob.apm("prune")
    args = _args(bob, pruned)
    assert pruned.returncode == 0, args
    assert not skill.exists() and rule.read_bytes() == edited, args
    assert f"Removed 1 personal file APM no longer deploys: {_LIVE_PERSONAL[1]}" in pruned.stdout
    kept = [ln for ln in pruned.stdout.splitlines() if f"personal file {_LIVE_PERSONAL[0]}" in ln]
    assert len(kept) == 1 and "APM did not write" not in kept[0], args
    assert _LIVE_PERSONAL[0] in _excluded(bob), args
    before = _state_bytes(bob)
    again = bob.apm("install")
    assert again.returncode == 0, _args(bob, again)
    assert _state_bytes(bob) == before, _args(bob, again)  # I2: prune left nothing to clean


def test_the_last_dependency_dropped_retires_its_personal_files(tmp_path) -> None:
    # J35 S5: an empty team (targets: []), ana's own claude, one dependency. Bob
    # uninstalls it and commits; ana pulls and installs: the dropped package's personal
    # files retire and are named, never "No changes" with the files left behind.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/live/apm.yml", "name: live\nversion: 1.0.0\n")
    ana.write("packages/live/.apm/skills/live/SKILL.md", _LIVE)
    ana.write("packages/live/.apm/instructions/live.instructions.md", _RULE)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: []\n"
        "dependencies:\n  apm:\n    - path: ./packages/live\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team: live, no team harness")
    assert set(_LIVE_PERSONAL) <= set(_receipt(ana)), _args(ana, setup)
    bob = world.dev("bob")
    dropped = bob.apm("uninstall", "./packages/live")
    assert dropped.returncode == 0, _args(bob, dropped)
    bob.commit_push("drop live")
    ana.pull()

    result = ana.apm("install")
    args = _args(ana, result)
    assert result.returncode == 0, args
    assert not any((ana.project / path).exists() for path in _LIVE_PERSONAL), args
    lines = result.stdout.splitlines()
    for path in _LIVE_PERSONAL:  # each retired file is named exactly once
        assert len([ln for ln in lines if path in ln]) == 1, (path, args)
    assert "No changes" not in result.stdout, args
    assert not set(_LIVE_PERSONAL) & set(_receipt(ana)), args


@pytest.mark.parametrize("record", ["invalid-json", "linked"])
def test_an_unreadable_overlay_record_never_blocks_an_uninstall(tmp_path, record: str) -> None:
    # #6985 x RC1: uninstall snapshots the owners installed before it ahead of the lock
    # save. An unreadable or linked overlay record must not abort that save: the
    # uninstall stands, the lock drops the package, and the record is named once.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    if record == "linked":
        outside = tmp_path / "elsewhere.json"
        outside.write_bytes(state.read_bytes())
        state.unlink()
        state.symlink_to(outside)
    else:
        state.write_bytes(b"{not json")
    held = state.read_bytes()

    result = bob.apm("uninstall", "./packages/live")

    args = _args(bob, result)
    assert result.returncode == 0, args
    lock = (bob.project / "apm.lock.yaml").read_text("utf-8")
    assert "packages/live" not in lock and "packages/review" in lock, args
    named = [ln for ln in (result.stdout + result.stderr).splitlines() if "harness-overlay" in ln]
    assert len(named) == 1, args
    assert state.read_bytes() == held, args  # an unreadable record keeps its bytes


def test_a_lost_lock_never_retires_personal_files(tmp_path) -> None:
    # #6985 review: with no apm.lock.yaml (lost or deleted by hand) nothing proves a
    # package removed, so a dependency-free install retires no personal file; the
    # lockless path only reports (#3188).
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    held = {path: (bob.project / path).read_bytes() for path in _receipt(bob)}
    assert set(_LIVE_PERSONAL) <= set(held), _args(bob, first)
    (bob.project / "apm.lock.yaml").unlink()
    manifest = (bob.project / "apm.yml").read_text("utf-8")
    bob.write("apm.yml", manifest.split("dependencies:")[0])

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert {p: (bob.project / p).read_bytes() for p in held} == held, args
    assert set(_receipt(bob)) == set(held), args
