"""A personal target's kept files name a way past them for that target alone (#7712).

The team declares ``targets: []``; a developer deploys a package to a personal
``--target opencode``. When APM cannot prove it wrote a file at a path it would
deploy (the record of that deploy is gone, or the file is the developer's own),
the file is kept, as before. The one ``[!]`` notice now names the files and the
command that replaces them for opencode only, which never edits ``apm.yml``;
the team remedy (``apm targets add``) stays the other choice. The printed way
out is run as printed.
"""

from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-LAW-outcome.printed_remedy_converges",
        "P-LAW-ownership.preserve_unowned",
    ),
]

_V1 = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_V2 = "---\nname: review\ndescription: Review\n---\nReview the change twice.\n"
_SOURCE = "packages/review/SKILL.md"
_DEPLOYED = ".agents/skills/review/SKILL.md"
_RECORD = ".git/apm/harness-overlay.json"
_TARGET = ("--target", "opencode")
_PRINTED = re.compile(r"run '(apm install[^']*)' to replace it with the package's copy")


def _team(world: TeamWorld) -> None:
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(_SOURCE, _V1)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: []\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team declares no targets")


def _args(result) -> tuple:
    return (result.command, result.returncode, result.stdout[-3000:], result.stderr[-3000:])


def _notices(result) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    return [line for line in lines if "Not deploying your opencode" in line]


def _deployed(bob: Dev) -> str:
    return (bob.project / _DEPLOYED).read_text(encoding="utf-8")


def _personal_deploy(world: TeamWorld) -> Dev:
    """Bob deploys the package to his personal opencode, then the package changes."""
    _team(world)
    bob = world.dev("bob")
    first = bob.apm("install", *_TARGET)
    assert first.returncode == 0 and _deployed(bob) == _V1, _args(first)
    assert (bob.project / _RECORD).is_file(), _args(first)
    bob.write(_SOURCE, _V2)
    return bob


def test_a_kept_personal_file_names_a_way_out_for_that_target_that_runs_as_printed(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    bob = _personal_deploy(world)
    (bob.project / _RECORD).unlink()
    manifest = (bob.project / "apm.yml").read_bytes()

    result = bob.apm("install", *_TARGET, "--refresh")

    args = _args(result)
    assert result.returncode == 0, args
    assert _deployed(bob) == _V1, ("the kept file was overwritten", args)
    notices = _notices(result)
    assert len(notices) == 1 and notices[0].startswith("[!]"), (notices, args)
    assert _DEPLOYED in notices[0] and "it is kept" in notices[0], (notices, args)
    printed = _PRINTED.search(notices[0])
    assert printed is not None and "for opencode only" in notices[0], (notices, args)
    assert printed.group(1) == "apm install --target opencode", (notices, args)
    assert notices[0].isascii(), notices

    # The way out, as printed: move the file aside, then run the command.
    aside = tmp_path / "aside" / "SKILL.md"
    aside.parent.mkdir()
    shutil.move(str(bob.project / _DEPLOYED), str(aside))
    followed = bob.apm(*shlex.split(printed.group(1))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert _deployed(bob) == _V2, ("the printed way out did not replace the file", args)
    assert aside.read_text(encoding="utf-8") == _V1, args
    assert (bob.project / "apm.yml").read_bytes() == manifest, ("apm.yml was edited", args)
    again = bob.apm("install", *_TARGET)
    assert again.returncode == 0 and not _notices(again), _args(again)


def test_control_with_the_record_in_place_the_same_command_updates_the_file(
    tmp_path: Path, lifecycle_world
) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    bob = _personal_deploy(world)

    result = bob.apm("install", *_TARGET, "--refresh")

    args = _args(result)
    assert result.returncode == 0 and not _notices(result), args
    assert _deployed(bob) == _V2, args


def test_a_foreign_file_at_that_path_is_kept_and_named(tmp_path: Path, lifecycle_world) -> None:
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = world.dev("bob")
    own = "my own review notes\n"
    bob.write(_DEPLOYED, own)
    manifest = (bob.project / "apm.yml").read_bytes()

    result = bob.apm("install", *_TARGET)

    args = _args(result)
    assert result.returncode == 0, args
    assert _deployed(bob) == own, ("a file APM did not write was overwritten", args)
    notices = _notices(result)
    assert len(notices) == 1 and _DEPLOYED in notices[0], (notices, args)
    assert "apm install --target opencode" in notices[0], (notices, args)
    assert (bob.project / "apm.yml").read_bytes() == manifest, args
