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
_COMMANDS = "packages/review/commands.md"
_DEPLOYED = ".agents/skills/review/SKILL.md"
_DEPLOYED_COMMANDS = ".agents/skills/review/commands.md"
_FOLDER = ".agents/skills/review/"
_RECORD = ".git/apm/harness-overlay.json"
_TARGET = ("--target", "opencode")
# The printed command, in single quotes, or double when it holds a quoted --root path.
_PRINTED = re.compile(r"run (['\"])(?P<command>apm install.*?)\1 to replace")
_ASIDE = re.compile(r"Move (.+?) aside, then run")


def _team(world: TeamWorld) -> None:
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(_SOURCE, _V1)
    ana.write(_COMMANDS, "Run the checks.\n")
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
    assert printed.group("command") == "apm install --target opencode", (notices, args)
    assert notices[0].isascii(), notices

    # The way out, as printed: move the skill's folder aside, then run the command.
    assert _ASIDE.search(notices[0]).group(1) == _FOLDER, notices
    aside = tmp_path / "aside"
    shutil.move(str(bob.project / _FOLDER), str(aside))
    followed = bob.apm(*shlex.split(printed.group("command"))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert _deployed(bob) == _V2, ("the printed way out did not replace the file", args)
    assert (aside / "SKILL.md").read_text(encoding="utf-8") == _V1, args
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
    assert len(notices) == 1 and notices[0].startswith("[!]"), (notices, args)
    assert _DEPLOYED in notices[0] and "it is kept" in notices[0], (notices, args)
    assert (bob.project / "apm.yml").read_bytes() == manifest, args
    lock = world.lock_bytes(bob)

    # The way out, as printed, replaces the file for opencode alone: the team lock keeps
    # its bytes (#7755 review).
    shutil.move(str(bob.project / _ASIDE.search(notices[0]).group(1)), str(tmp_path / "aside"))
    followed = bob.apm(*shlex.split(_PRINTED.search(notices[0]).group("command"))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert _deployed(bob) == _V1, args
    assert (tmp_path / "aside" / "SKILL.md").read_text(encoding="utf-8") == own, args
    assert world.lock_bytes(bob) == lock, ("the printed command changed apm.lock.yaml", args)
    assert (bob.project / "apm.yml").read_bytes() == manifest, args


def test_a_changed_file_of_a_skill_is_replaced_by_moving_its_folder_as_printed(
    tmp_path: Path, lifecycle_world
) -> None:
    """Copilot on #7755: only commands.md differs, so the notice names it, but the way out
    moves the skill's folder; moving that one file left an unclaimed folder APM refused."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = world.dev("bob")
    assert bob.apm("install", *_TARGET).returncode == 0
    (bob.project / _RECORD).unlink()
    bob.write(_COMMANDS, "Run the checks twice.\n")

    result = bob.apm("install", *_TARGET, "--refresh")

    args = _args(result)
    notices = _notices(result)
    assert len(notices) == 1 and _DEPLOYED_COMMANDS in notices[0], (notices, args)
    assert _DEPLOYED not in notices[0].split(" Move ")[0], (notices, args)
    assert _ASIDE.search(notices[0]).group(1) == _FOLDER, (notices, args)
    shutil.move(str(bob.project / _FOLDER), str(tmp_path / "aside"))
    followed = bob.apm(*shlex.split(_PRINTED.search(notices[0]).group("command"))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert "not managed by APM" not in followed.stdout + followed.stderr, args
    deployed = (bob.project / _DEPLOYED_COMMANDS).read_text(encoding="utf-8")
    assert deployed == "Run the checks twice.\n", args
    assert _deployed(bob) == _V1, args


@pytest.mark.parametrize("root", ["out", "out dir"], ids=["root", "root-with-a-space"])
def test_under_root_the_printed_way_out_replaces_the_file_in_the_deploy_folder(
    tmp_path: Path, lifecycle_world, root: str
) -> None:
    """Copilot on #7755: with --root DIR the command keeps --root, so it deploys into DIR.
    O13a review: it names the redirect's bound root word, which survives the shell even
    when DIR holds a space, so the way out runs as printed."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = world.dev("bob")
    own = "my own review notes\n"
    bob.write(f"{root}/{_DEPLOYED}", own)

    result = bob.apm("install", "--root", root, *_TARGET)

    args = _args(result)
    assert result.returncode == 0, args
    notices = _notices(result)
    assert len(notices) == 1, (notices, args)
    printed = _PRINTED.search(notices[0])
    assert printed is not None and "--root" in printed.group("command"), (notices, args)
    folder = Path(_ASIDE.search(notices[0]).group(1))
    assert folder == (bob.project / root / _FOLDER).resolve(), (notices, args)
    shutil.move(str(folder), str(tmp_path / "aside"))
    followed = bob.apm(*shlex.split(printed.group("command"))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert (bob.project / root / _DEPLOYED).read_text(encoding="utf-8") == _V1, args
    assert not (bob.project / _DEPLOYED).exists(), ("deployed outside --root", args)
    assert (tmp_path / "aside" / "SKILL.md").read_text(encoding="utf-8") == own, args


def test_under_a_non_ascii_root_on_a_cp1252_console_the_way_out_names_its_placeholder(
    tmp_path: Path, lifecycle_world
) -> None:
    """O13a review: a root no shell word can carry is printed as <deploy-root> with its
    substitution step, on a cp1252 console without a crash; the step, done as printed,
    deploys into that root."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bob = world.dev("bob")
    bob.env["PYTHONIOENCODING"] = "cp1252"
    root = "caf\u00e9"
    own = "my own review notes\n"
    bob.write(f"{root}/{_DEPLOYED}", own)

    result = bob.apm("install", "--root", root, *_TARGET)

    args = _args(result)
    assert result.returncode == 0 and "Traceback" not in result.stderr, args
    notices = _notices(result)
    assert len(notices) == 1, (notices, args)
    printed = _PRINTED.search(notices[0])
    assert printed is not None, (notices, args)
    assert printed.group("command") == "apm install --target opencode --root <deploy-root>", args
    assert "Replace <deploy-root> with the path of" in notices[0], (notices, args)
    assert notices[0].isascii(), notices
    # The step as printed: fill in the root, move the skill folder aside, run the command.
    deploy = (bob.project / root).resolve()
    command = printed.group("command").replace("<deploy-root>", shlex.quote(str(deploy)))
    shutil.move(str(deploy / _FOLDER), str(tmp_path / "aside"))
    followed = bob.apm(*shlex.split(command)[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert (deploy / _DEPLOYED).read_text(encoding="utf-8") == _V1, args
    assert (tmp_path / "aside" / "SKILL.md").read_text(encoding="utf-8") == own, args


def test_after_legacy_skill_paths_the_printed_way_out_keeps_the_flag(
    tmp_path: Path, lifecycle_world
) -> None:
    """#7755 review: after `apm install --legacy-skill-paths` the printed command keeps the
    flag, so it redeploys the skill folder that was moved aside, not .agents/skills."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    bob = _personal_deploy_legacy(world)
    legacy_skill = bob.project / ".opencode" / "skills" / "review" / "SKILL.md"
    assert legacy_skill.read_text(encoding="utf-8") == _V1
    (bob.project / _RECORD).unlink()
    bob.write(_SOURCE, _V2)

    result = bob.apm("install", *_TARGET, "--legacy-skill-paths", "--refresh")

    args = _args(result)
    notices = _notices(result)
    assert len(notices) == 1 and notices[0].startswith("[!]"), (notices, args)
    printed = _PRINTED.search(notices[0])
    assert printed is not None, (notices, args)
    assert printed.group("command") == "apm install --target opencode --legacy-skill-paths", notices
    assert _ASIDE.search(notices[0]).group(1) == ".opencode/skills/review/", (notices, args)
    shutil.move(str(legacy_skill.parent), str(tmp_path / "aside"))
    followed = bob.apm(*shlex.split(printed.group("command"))[1:])

    args = _args(followed)
    assert followed.returncode == 0 and not _notices(followed), args
    assert legacy_skill.read_text(encoding="utf-8") == _V2, args
    assert not (bob.project / _DEPLOYED).exists(), ("deployed to .agents/skills", args)


def _personal_deploy_legacy(world: TeamWorld) -> Dev:
    _team(world)
    bob = world.dev("bob")
    first = bob.apm("install", *_TARGET, "--legacy-skill-paths")
    assert first.returncode == 0, _args(first)
    return bob
