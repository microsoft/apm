"""A package hook entry the user moved to another event stays and is named in every run.

PROMISE: P-LAW-ownership.preserve_unowned -- the user moved an inline package
hook in ``~/.claude/settings.json`` from its recorded event to another one.
APM cannot prove it wrote the moved copy (it never writes an entry under an
event its record does not name), so it never removes it; but nothing APM
leaves behind is left unnamed: every uninstall or install that keeps it names
the file, the event it sits under and the package entry it matches (by the
package's full name on every path), once per command, exit 0. The record
stays through every retire, so each later uninstall or install names it again
rather than going silent. Every install
that retires the package's hooks names it in that run: a denied install, one
that narrows the package away from claude, one that drops the package, and one
where the package turns Codex native. A dry run and a run that fails first
name nothing, and the next real run names it. A user's
own identical copy under another event, next to the package entry still in
place, is not called a moved entry. When one package deploys the same entry
under two events and the user edits one copy, that copy is named as edited
whichever event it sits under, and again on the next install; when the user
moves both copies into one third event, each is named in its own line, every
run; a copy left in its own event, its twin deleted, is never named as the
other event's moved copy, and the deleted twin's record is dropped. An entry edited
in place, not moved, is named on every later command once a retire leaves it;
an uninstall of it refuses and changes nothing, as for any edited entry, and
its printed remedy, followed as printed, finishes the uninstall. Once the
user removes a kept entry, later commands name nothing. Another package's
hook merged into the same file keeps the moved entry's record, so later
commands still name it, once and only under its own package; another
package's identical copy never stands in for it, and two packages' identical
moved copies keep one record each. A local bundle
whose entry the user moved uninstalls at user scope: the entry is named and
kept, not refused. A moved entry that runs the removed package's script is
named in one line that also names the kept script, and the script stays.
Dropping the package names its moved entry even when a kept copy of another
of its hooks is named too. Two moved entries whose commands print alike are
counted in one line. A package update keeps the moved entry's record, so a
later denied install and uninstall still name it; so does an approved install
that redeploys the package's original entry. A copy moved back after a denied
install retired that redeploy is named and kept, and the uninstall finishes;
an edited copy there still refuses, and restoring it as printed finishes it.
The record a denied install keeps for a moved entry never proves a copy the
user later adds under the recorded event: the next install or uninstall keeps
and names it.
CELL: OP=uninstall|deny+install|install|dry-run|update SRC=git PRIM=hook(merged, inline)
SCOPE=user STATE=moved-event TGT=claude
"""

from __future__ import annotations

import copy
import json
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, skill_md

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I5", "P-INV-I9"),
]

_FROM, _TO = "PreToolUse", "PostToolUse"
_COMMAND = "echo moved-hook"
_MOVED = (
    "Kept a hook entry in ~/.claude/settings.json under PostToolUse/Bash (command: echo "
    "moved-hook): it matches test/hookpkg's PreToolUse/Bash entry, but APM has no record "
    "of writing it under PostToolUse (it may be yours), and it can still run. If you do "
    "not want it to run, remove it from that file."
)


def _inline_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {_FROM: [entry]}}))


def _flat(text: str) -> str:
    return " ".join(text.split())


class MovedWorld:
    """One inline hook package installed at user scope."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path, package=_inline_package) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = self.world.isolated.home
        self.dep = self.world.publish("hookpkg", package)
        self.manifest()
        self.config = self.home / ".claude" / "settings.json"
        self.sidecar = self.config.parent / _APM_HOOKS_SIDECAR

    def manifest(self, *extra: object, deps: list | None = None, targets=("claude",)) -> None:
        dump_yaml(
            {
                "name": "user",
                "version": "1.0.0",
                "targets": list(targets),
                "dependencies": {"apm": [self.dep, *extra] if deps is None else deps},
                "executables": {"allow": {self.dep: {"hooks": True}}},
            },
            self.world.isolated.config_root / "apm.yml",
        )

    def run(self, *args: str) -> tuple[int, str]:
        result = self.world.apm(*args, cwd=self.home, expect=None)
        return result.returncode, _flat(result.stdout + "\n" + result.stderr)

    def hooks(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))["hooks"]

    def install(self) -> dict:
        rc, out = self.run("install", "-g")
        assert rc == 0, out
        (entry,) = self.hooks()[_FROM]  # positive control: the package entry is deployed
        assert _COMMAND in json.dumps(entry)
        return entry

    def move(self) -> dict:
        """Move the package entry from its recorded event to another one, as a user would."""
        settings = json.loads(self.config.read_text(encoding="utf-8"))
        (entry,) = settings["hooks"].pop(_FROM)
        settings["hooks"][_TO] = [entry]
        settings["theme"] = "dark"  # a user key the cleanup must keep
        write(self.config, json.dumps(settings, indent=2) + "\n")
        assert _FROM in json.loads(self.sidecar.read_text(encoding="utf-8"))  # still recorded
        return entry

    def deny(self) -> None:
        rc, out = self.run("deny", "-g", self.dep)
        assert rc == 0, out

    def edit_in_place(self) -> dict:
        """Edit the package entry's command where it is, as a user would."""
        settings = json.loads(self.config.read_text(encoding="utf-8"))
        (edited,) = settings["hooks"][_FROM]
        edited["hooks"][0]["command"] = "echo moved-hook --edited"
        write(self.config, json.dumps(settings, indent=2) + "\n")
        return edited

    def declared(self) -> list:
        manifest = load_yaml(self.world.isolated.config_root / "apm.yml") or {}
        return (manifest.get("dependencies") or {}).get("apm") or []


def test_uninstall_names_the_entry_the_user_moved_to_another_event(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    before = moved.config.read_text(encoding="utf-8")

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    assert moved.config.read_text(encoding="utf-8") == before  # the moved entry stays as is
    assert moved.hooks() == {_TO: [entry]}
    assert out.count(_MOVED) == 1, out
    assert out.count("Kept") == 1, out


def test_a_denied_install_names_the_moved_entry_once(tmp_path: Path, apm_binary_path: Path) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    moved.deny()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    assert settings["hooks"] == {_TO: [entry]}  # kept as is; the denied hook is not redeployed
    assert settings["theme"] == "dark"
    assert out.count(_MOVED) == 1, out


def test_an_uninstall_after_a_denied_install_names_the_moved_entry_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    moved.deny()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out
    before = moved.config.read_bytes()

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    assert moved.config.read_bytes() == before
    assert json.loads(moved.config.read_text(encoding="utf-8"))["hooks"] == {_TO: [entry]}
    assert out.count(_MOVED) == 1, out


def test_a_repeated_denied_install_names_the_moved_entry_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    moved.deny()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out
    before = moved.config.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert moved.config.read_bytes() == before
    assert json.loads(moved.config.read_text(encoding="utf-8"))["hooks"] == {_TO: [entry]}
    assert out.count(_MOVED) == 1, out


def test_an_edited_entry_is_named_on_a_denied_install_and_the_uninstall_after_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Not moved, edited in place: each later command names it once and removes nothing.

    The denied install keeps it (exit 0); the uninstall after it refuses, as
    an uninstall of any edited entry does (exit 1, nothing changed).
    """
    world = MovedWorld(tmp_path, apm_binary_path)
    world.install()
    edited = world.edit_in_place()
    world.deny()
    before = world.config.read_bytes()
    manifest = (world.world.isolated.config_root / "apm.yml").read_bytes()

    rc, out = world.run("install", "-g")

    assert rc == 0, out
    assert world.config.read_bytes() == before
    assert out.count("PreToolUse/Bash entry") == 1, out
    assert "it differs from what APM deployed" in out, out
    rc, out = world.run("uninstall", "-g", world.dep)
    assert rc == 1, out
    assert world.config.read_bytes() == before
    assert json.loads(world.config.read_text(encoding="utf-8"))["hooks"] == {_FROM: [edited]}
    assert (world.world.isolated.config_root / "apm.yml").read_bytes() == manifest
    assert out.count("PreToolUse/Bash entry") == 1, out
    assert _REFUSED in out, out
    assert _STOPPED in out, out
    assert _REMEDY.search(out), out


_REFUSED = (
    "Cannot remove a hook entry in .claude/settings.json that matches test/hookpkg's "
    "former PreToolUse/Bash entry (command: echo [REDACTED]): APM cannot prove "
    "it wrote it."
)
_STOPPED = (
    "Uninstall stopped: managed hook cleanup is incomplete; apm.yml, apm.lock.yaml and "
    "deployed files were not changed."
)
_REMEDY = re.compile(
    r"Restore or delete each hook entry or file named above, then run "
    r"(['\"])(apm uninstall -g test/hookpkg)\1 to remove the packages\."
)
_NAMED = ("Kept a hook entry", "Cannot remove", "matches test/hookpkg")


@pytest.mark.parametrize("step", ["delete", "restore"])
def test_the_printed_remedy_followed_as_printed_finishes_the_refused_uninstall(
    tmp_path: Path, apm_binary_path: Path, step: str
) -> None:
    """Delete the named entry, or restore the deployed one, then run the printed command."""
    world = MovedWorld(tmp_path, apm_binary_path)
    deployed = world.install()
    world.edit_in_place()
    world.deny()
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    rc, out = world.run("uninstall", "-g", world.dep)
    assert rc == 1, out
    printed = _REMEDY.search(out)
    assert printed, out
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    if step == "restore":
        settings["hooks"][_FROM] = [deployed]
    else:
        del settings["hooks"][_FROM]
    settings["theme"] = "dark"
    write(world.config, json.dumps(settings, indent=2) + "\n")
    argv = shlex.split(printed.group(2))
    assert argv[0] == "apm", argv

    rc, out = world.run(*argv[1:])

    assert rc == 0, out
    assert not [text for text in _NAMED if text in out], out
    assert world.dep not in world.declared()
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    assert "moved-hook" not in json.dumps(settings), settings  # the entry is gone
    assert settings["theme"] == "dark"
    assert not world.sidecar.exists() or "hookpkg" not in world.sidecar.read_text(encoding="utf-8")


def test_an_unedited_entry_a_denied_install_retires_leaves_a_clean_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the retire removes the unedited entry and its record; uninstall exits 0."""
    world = MovedWorld(tmp_path, apm_binary_path)
    world.install()
    world.deny()
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    # Retired: the file APM created goes once it holds nothing else.
    assert not world.config.exists()
    assert not [text for text in _NAMED if text in out], out

    rc, out = world.run("uninstall", "-g", world.dep)

    assert rc == 0, out
    assert not [text for text in _NAMED if text in out], out
    assert not world.config.exists()
    assert world.dep not in world.declared()
    assert not world.sidecar.exists() or "hookpkg" not in world.sidecar.read_text(encoding="utf-8")


def test_once_the_user_removes_a_kept_entry_later_commands_name_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    moved.deny()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    del settings["hooks"][_TO]  # the user follows the step and removes it
    write(moved.config, json.dumps(settings, indent=2) + "\n")
    before = moved.config.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert not [text for text in _NAMED if text in out], out
    assert moved.config.read_bytes() == before
    rc, out = moved.run("uninstall", "-g", moved.dep)
    assert rc == 0, out
    assert not [text for text in _NAMED if text in out], out
    assert json.loads(moved.config.read_text(encoding="utf-8"))["theme"] == "dark"
    assert moved.dep not in moved.declared()


def _two_event_package(root: Path, name: str) -> None:
    """The same hook entry, deployed under two events."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]}
    hooks = {"hooks": {_FROM: [entry], _TO: [copy.deepcopy(entry)]}}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps(hooks))


@pytest.mark.parametrize("copy_index", [0, 1], ids=["first-recorded", "other"])
def test_an_edited_copy_is_named_under_either_event_of_a_two_event_package(
    tmp_path: Path, apm_binary_path: Path, copy_index: int
) -> None:
    """Either event's copy, once edited, is named, not dropped, and again on the next install."""
    world = MovedWorld(tmp_path, apm_binary_path, package=_two_event_package)
    world.install()
    first = list(json.loads(world.sidecar.read_text(encoding="utf-8")))[copy_index]
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    (edited,) = settings["hooks"][first]
    edited["hooks"][0]["command"] = "echo moved-hook --edited"
    write(world.config, json.dumps(settings, indent=2) + "\n")

    rc, out = world.run("install", "-g")

    assert rc == 0, out
    hooks = json.loads(world.config.read_text(encoding="utf-8"))["hooks"]
    assert edited in hooks[first]  # the user's edit is kept
    named = re.findall(r"an edited hook entry in \S+ that matches \S+'s (\w+)/Bash entry", out)
    assert named == [first], out
    assert "it differs from what APM deployed" in out, out
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    assert edited in json.loads(world.config.read_text(encoding="utf-8"))["hooks"][first]
    again = re.findall(r"an edited hook entry in \S+ that matches \S+'s (\w+)/Bash entry", out)
    assert again == [first], out


_THIRD = "SessionStart"
_FROM_EVENT = re.compile(
    rf"under {_THIRD}/Bash \(command: echo moved-hook\): it matches test/hookpkg's "
    r"(\w+)/Bash entry"
)


def test_both_copies_of_a_two_event_package_moved_to_one_event_are_named_each_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Identical copies moved from two events into a third: one line each, every run."""
    world = MovedWorld(tmp_path, apm_binary_path, package=_two_event_package)
    world.install()
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    settings["hooks"] = {_THIRD: [settings["hooks"].pop(_FROM)[0], settings["hooks"].pop(_TO)[0]]}
    write(world.config, json.dumps(settings, indent=2) + "\n")
    world.deny()

    for _run in range(2):
        rc, out = world.run("install", "-g")

        assert rc == 0, out
        hooks = json.loads(world.config.read_text(encoding="utf-8"))["hooks"]
        assert len(hooks[_THIRD]) == 2  # both moved copies are kept
        assert sorted(_FROM_EVENT.findall(out)) == sorted([_FROM, _TO]), out


def _recorded_events(world: MovedWorld) -> dict:
    """Each event of the record file holding a test/hookpkg record, with its kept tags."""
    sidecar = (
        json.loads(world.sidecar.read_text(encoding="utf-8")) if world.sidecar.exists() else {}
    )
    return {
        event: sorted("_apm_kept" in r for r in records if "hookpkg" in str(r.get("_apm_source")))
        for event, records in sidecar.items()
        if isinstance(records, list)
        and any("hookpkg" in str(r.get("_apm_source")) for r in records)
    }


def test_a_copy_left_in_its_own_event_is_never_named_as_the_other_events_moved_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: one copy in place answers its own kept record only, never the other event's.

    An approved redeploy then a denied retire leave a kept record under each event;
    the user puts one copy back where it was recorded and deletes the other. No
    later run calls that copy moved from the other event, and the record of the
    deleted copy is dropped.
    """
    world = MovedWorld(tmp_path, apm_binary_path, package=_two_event_package)
    world.install()
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    settings["hooks"] = {_THIRD: [settings["hooks"].pop(_FROM)[0], settings["hooks"].pop(_TO)[0]]}
    write(world.config, json.dumps(settings, indent=2) + "\n")
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    world.deny()
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    assert _recorded_events(world) == {_FROM: [True], _TO: [True]}  # positive control
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    (back, _deleted) = settings["hooks"].pop(_THIRD)
    settings["hooks"][_FROM] = [back]
    write(world.config, json.dumps(settings, indent=2) + "\n")

    for _run in range(2):
        rc, out = world.run("install", "-g")

        assert rc == 0, out
        assert world.hooks() == {_FROM: [back]}, out
        assert f"matches test/hookpkg's {_TO}/Bash entry" not in out, out
        assert _TO not in _recorded_events(world), out


def test_merge_and_uninstall_name_the_moved_entry_by_the_same_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    owner = re.compile(r"it matches (\S+)'s PreToolUse/Bash entry")
    merged = MovedWorld(tmp_path / "merge", apm_binary_path)
    deployed = merged.install()
    entry = merged.move()
    removed = MovedWorld(tmp_path / "uninstall", apm_binary_path)
    removed.install()
    removed.move()

    rc, merge_out = merged.run("install", "-g")
    assert rc == 0, merge_out
    rc, uninstall_out = removed.run("uninstall", "-g", removed.dep)
    assert rc == 0, uninstall_out

    hooks = json.loads(merged.config.read_text(encoding="utf-8"))["hooks"]
    assert hooks[_TO] == [entry]
    assert [e["hooks"] for e in hooks[_FROM]] == [deployed["hooks"]]  # redeployed in place
    assert merge_out.count(_MOVED) == 1, merge_out
    assert merge_out.count("Kept") == 1, merge_out  # the redeployed entry is APM's: not named
    assert owner.findall(merge_out) == owner.findall(uninstall_out) == ["test/hookpkg"]


def test_a_dry_run_after_a_deny_names_nothing_and_the_next_install_names_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    moved.deny()
    config, sidecar = moved.config.read_bytes(), moved.sidecar.read_bytes()

    rc, out = moved.run("install", "-g", "--dry-run")

    assert rc == 0, out
    assert (moved.config.read_bytes(), moved.sidecar.read_bytes()) == (config, sidecar)
    assert "under PostToolUse" not in out, out
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out


def test_an_unreadable_record_file_does_not_change_a_denied_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    moved.deny()
    write(moved.sidecar, '{"PreToolUse": [')
    config, sidecar = moved.config.read_bytes(), moved.sidecar.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert (moved.config.read_bytes(), moved.sidecar.read_bytes()) == (config, sidecar)
    assert "under PostToolUse" not in out, out
    assert "Traceback" not in out, out


def test_a_failed_denied_install_keeps_the_record_and_the_next_run_names_the_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    moved.deny()
    broken = moved.world.publish("brokenpkg", lambda root, _name: write(root / "apm.yml", "a: [\n"))
    moved.manifest(broken)
    config, sidecar = moved.config.read_bytes(), moved.sidecar.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc != 0, out
    assert (moved.config.read_bytes(), moved.sidecar.read_bytes()) == (config, sidecar)
    assert "under PostToolUse" not in out, out
    moved.manifest()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out


def test_the_users_own_copy_under_another_event_is_not_called_moved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The package entry is still in place: the user's identical copy elsewhere is theirs."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    deployed = moved.install()
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    own = copy.deepcopy(deployed)
    settings["hooks"][_TO] = [own]
    write(moved.config, json.dumps(settings, indent=2) + "\n")

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    hooks = json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]
    assert hooks == {_TO: [own]}  # the package entry went; the user's copy stayed
    assert "under PostToolUse" not in out, out
    assert "no record of writing it under" not in out, out


def test_a_users_different_hook_under_another_event_is_never_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo my-own-hook"}]}
    settings["hooks"][_TO].append(own)
    write(moved.config, json.dumps(settings, indent=2) + "\n")

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    hooks = json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]
    assert hooks == {_TO: [entry, own]}
    assert out.count(_MOVED) == 1, out
    assert "my-own-hook" not in out, out


def test_narrowing_the_package_away_from_claude_names_the_moved_entry_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Its claude records are retired as an excluded target: the moved entry is named first."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    moved.manifest(deps=[{"git": moved.dep, "targets": ["copilot"]}])
    before = moved.config.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert moved.config.read_bytes() == before
    assert out.count(_MOVED) == 1, out


def test_dropping_the_package_from_the_manifest_names_the_moved_entry_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The orphan cleanup retires the package's hooks: the moved entry is named, not removed."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    moved.move()
    other = moved.world.publish(
        "otherpkg",
        lambda root, name: (
            write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n"),
            write(
                root / ".apm" / "instructions" / "other.instructions.md",
                "---\napplyTo: '**'\ndescription: Other\n---\nOther.\n",
            ),
        ),
    )
    moved.manifest(deps=[other])
    before = moved.config.read_bytes()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert moved.config.read_bytes() == before
    assert out.count(_MOVED) == 1, out


def _other_package(event: str):
    def author(root: Path, name: str) -> None:
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo other-hook"}]}
        write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {event: [entry]}}))

    return author


@pytest.mark.parametrize("event", ["Stop", _TO], ids=["other-event", "same-event"])
def test_another_packages_merge_keeps_the_moved_entrys_record(
    tmp_path: Path, apm_binary_path: Path, event: str
) -> None:
    """A second package's hooks merge into the file: the moved entry stays named, by its owner."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    moved.deny()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert out.count(_MOVED) == 1, out
    other = moved.world.publish("otherpkg", _other_package(event))
    manifest = load_yaml(moved.world.isolated.config_root / "apm.yml")
    manifest["dependencies"]["apm"].append(other)
    manifest.setdefault("executables", {}).setdefault("allow", {})[other] = {"hooks": True}
    dump_yaml(manifest, moved.world.isolated.config_root / "apm.yml")

    rc, merged = moved.run("install", "-g")
    assert rc == 0, merged
    assert _FROM in json.loads(moved.sidecar.read_text(encoding="utf-8"))  # the merge keeps it
    rc, again = moved.run("install", "-g")
    assert rc == 0, again
    assert _FROM in json.loads(moved.sidecar.read_text(encoding="utf-8"))
    rc, removed = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, removed
    hooks = moved.hooks()
    assert entry in hooks[_TO]  # kept where the user put it
    assert "echo other-hook" in json.dumps(hooks[event])  # the other package is deployed
    for out in (merged, again, removed):
        assert out.count(_MOVED) == 1, out
        assert "matches test/otherpkg" not in out, out


_NAMED_OWNER = re.compile(
    r"Kept a hook entry in ~/\.claude/settings\.json under PostToolUse/Bash \(command: echo "
    r"moved-hook\): it matches test/(\w+)'s PreToolUse/Bash entry"
)


def _with_twin(moved: MovedWorld) -> str:
    """A second package deploying a hook byte-identical to hookpkg's, both installed."""
    twin = moved.world.publish("apkg", _inline_package)
    moved.manifest(twin)
    manifest = load_yaml(moved.world.isolated.config_root / "apm.yml")
    manifest["executables"]["allow"][twin] = {"hooks": True}
    dump_yaml(manifest, moved.world.isolated.config_root / "apm.yml")
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert len(moved.hooks()[_FROM]) == 2, moved.hooks()  # positive control: one copy each
    return twin


def _move_copies(moved: MovedWorld, count: int) -> None:
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    copies = settings["hooks"][_FROM]
    settings["hooks"][_TO] = [copies.pop() for _ in range(count)]
    if not copies:
        del settings["hooks"][_FROM]
    write(moved.config, json.dumps(settings, indent=2) + "\n")


def test_another_packages_identical_copy_never_stands_in_for_the_moved_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two packages deploy one identical hook; the user moves one copy: it is named every run."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    _with_twin(moved)
    _move_copies(moved, 1)
    moved.deny()

    rc, denied = moved.run("install", "-g")
    assert rc == 0, denied
    after_deny = moved.config.read_bytes()
    rc, again = moved.run("install", "-g")

    assert rc == 0, again
    hooks = json.loads(after_deny)["hooks"]
    assert len(hooks[_TO]) == 1, hooks  # the moved copy is kept as is
    assert len(hooks.get(_FROM, [])) == 1, hooks  # apkg's own copy stays deployed
    assert len(_NAMED_OWNER.findall(denied)) == 1, denied
    assert len(_NAMED_OWNER.findall(again)) == 1, again
    assert moved.config.read_bytes() == after_deny


def test_a_third_packages_merge_keeps_both_owners_moved_records(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Both packages' identical copies moved: a later merge keeps each owner's record."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    twin = _with_twin(moved)
    _move_copies(moved, 2)
    moved.deny()
    rc, out = moved.run("deny", "-g", twin)
    assert rc == 0, out
    rc, denied = moved.run("install", "-g")
    assert rc == 0, denied
    other = moved.world.publish("otherpkg", _other_package("Stop"))
    manifest = load_yaml(moved.world.isolated.config_root / "apm.yml")
    manifest["dependencies"]["apm"].append(other)
    manifest.setdefault("executables", {}).setdefault("allow", {})[other] = {"hooks": True}
    dump_yaml(manifest, moved.world.isolated.config_root / "apm.yml")

    rc, merged = moved.run("install", "-g")
    assert rc == 0, merged
    records = json.loads(moved.sidecar.read_text(encoding="utf-8")).get(_FROM, [])
    rc, again = moved.run("install", "-g")
    assert rc == 0, again
    rc, first = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, first
    assert sorted(r["_apm_source"].rsplit("/", 1)[-1] for r in records) == ["apkg", "hookpkg"]
    assert sorted(_NAMED_OWNER.findall(denied)) == ["apkg", "hookpkg"], denied
    assert sorted(_NAMED_OWNER.findall(merged)) == ["apkg", "hookpkg"], merged
    assert sorted(_NAMED_OWNER.findall(again)) == ["apkg", "hookpkg"], again
    assert _NAMED_OWNER.findall(first) == ["hookpkg"], first
    assert len(moved.hooks()[_TO]) == 2  # both moved copies stay where the user put them


def _script_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    command = f"bash ./scripts/{name}.sh"
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {_FROM: [entry]}}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


def test_a_moved_entry_running_the_packages_script_is_named_once_and_keeps_the_script(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A moved entry runs the removed package's script: ONE line names it and the script stays."""
    moved = MovedWorld(tmp_path, apm_binary_path, package=_script_package)
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    (script,) = (moved.config.parent / "hooks").rglob("hookpkg.sh")  # positive control
    entry = moved.move()

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    assert moved.hooks() == {_TO: [entry]}, out
    assert script.is_file(), out  # the kept entry never runs a missing file
    assert out.count("[!]") == 1, out  # named once per command (#7744 review)
    assert "runs a script of the removed package" not in out, out
    line = (
        "[!] Kept a hook entry in ~/.claude/settings.json under PostToolUse/Bash (command: "
        "bash [REDACTED]): it matches test/hookpkg's PreToolUse/Bash entry, but APM has no "
        "record of writing it under PostToolUse (it may be yours), and it can still run, so "
        "APM also kept the script it runs (~/.claude/hooks/hookpkg/scripts/hookpkg.sh). If "
        "you do not want it to run, remove it from that file, then delete that script."
    )
    assert out.count(line) == 1, out


def _inline_bundle(world: MarketplacePackWorld, tmp_path: Path) -> tuple[Path, str]:
    producer = world.isolated.work_root / "hookpkg"
    write(
        producer / "apm.yml",
        "name: hookpkg\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(producer / ".apm" / "skills" / "hs" / "SKILL.md", skill_md("hs"))
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo bundle-hook"}]}
    write(producer / ".apm" / "hooks" / "hooks.json", json.dumps({"hooks": {_FROM: [entry]}}))
    (producer / ".claude").mkdir()
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "hookpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def test_a_local_bundle_uninstall_names_the_moved_entry_and_does_not_refuse(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A moved entry is never refused: the bundle uninstall names it once, keeps it, exit 0."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _inline_bundle(world, tmp_path)
    home = world.isolated.home
    (home / ".claude").mkdir(exist_ok=True)
    dump_yaml(
        {
            "name": "user",
            "version": "0.1.0",
            "targets": ["claude"],
            "executables": {"allow": {key: {"hooks": True}}},
        },
        home / ".apm" / "apm.yml",
    )
    world.apm(world.isolated.work_root, "install", "-g", str(bundle))
    config = home / ".claude" / "settings.json"
    settings = json.loads(config.read_text(encoding="utf-8"))
    (entry,) = settings["hooks"].pop(_FROM)  # positive control: the bundle entry is deployed
    settings["hooks"][_TO] = [entry]
    write(config, json.dumps(settings, indent=2) + "\n")
    named = re.compile(
        r"Kept a hook entry in ~/\.claude/settings\.json under PostToolUse/Bash "
        r"\(command: echo bundle-hook\): it matches \S+'s PreToolUse/Bash entry"
    )

    result = world.apm(world.isolated.work_root, "uninstall", "-g", "hookpkg", expect=None)

    out = _flat(result.stdout + "\n" + result.stderr)
    assert result.returncode == 0, out
    assert len(named.findall(out)) == 1, out
    assert "Cannot remove" not in out, out
    assert "Uninstall stopped" not in out, out
    assert json.loads(config.read_text(encoding="utf-8"))["hooks"] == {_TO: [entry]}


def _codex_plugin(root: Path, name: str) -> None:
    """The same package, republished as a Codex compatibility plugin (no apm.yml)."""
    for stale in (root / "apm.yml", root / ".apm" / "hooks" / f"{name}.json"):
        stale.unlink()
    write(
        root / ".codex-plugin" / "plugin.json",
        json.dumps({"name": name, "version": "2.0.0", "skills": "./skills"}),
    )
    write(
        root / "skills" / name / "SKILL.md",
        f"---\nname: {name}\ndescription: Inert native fixture\n---\nInert.\n",
    )


@pytest.mark.requires_runtime_codex(min_version="0.163.0")
def test_a_package_turning_codex_native_names_the_moved_entry_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Codex native registration retires the package's loose hooks: the moved entry is named."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.manifest(targets=("claude", "codex"))
    moved.install()
    moved.move()
    repository = moved.world.repos["hookpkg"]
    _codex_plugin(repository.worktree, "hookpkg")
    moved.world.factory.commit(repository, message="native")
    before = moved.config.read_bytes()

    rc, out = moved.run("install", "-g", "--update")

    assert rc == 0, out
    assert moved.config.read_bytes() == before
    assert out.count(_MOVED) == 1, out


def _moved_and_copied_package(root: Path, name: str) -> None:
    """Two hooks under one event: the user moves one and copies the other."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]},
        {"matcher": "Read", "hooks": [{"type": "command", "command": "echo copied-hook"}]},
    ]
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {_FROM: entries}}))


def _instructions_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    write(
        root / ".apm" / "instructions" / "other.instructions.md",
        "---\napplyTo: '**'\ndescription: Other\n---\nOther.\n",
    )


def test_dropping_the_package_names_its_moved_entry_next_to_a_kept_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The orphan cleanup names the copy no record proves and the moved entry, each once."""
    moved = MovedWorld(tmp_path, apm_binary_path, package=_moved_and_copied_package)
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    (entry, copied) = sorted(settings["hooks"].pop(_FROM), key=lambda e: e["matcher"])
    settings["hooks"][_FROM] = [copied, copy.deepcopy(copied)]  # the user's identical copy
    settings["hooks"][_TO] = [entry]
    write(moved.config, json.dumps(settings, indent=2) + "\n")
    moved.manifest(deps=[moved.world.publish("otherpkg", _instructions_package)])

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    hooks = moved.hooks()
    assert hooks[_TO] == [entry]  # the moved entry stays where the user put it
    assert hooks[_FROM] == [copied]  # the recorded copy goes, the unproven one stays
    assert out.count(_MOVED) == 1, out
    assert out.count("cannot show who wrote this copy") == 1, out


def _masked_package(root: Path, name: str) -> None:
    """Two hooks whose printed commands are masked to the same text."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
        for command in ("echo moved --one", "echo moved --two")
    ]
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {_FROM: entries}}))


_MASKED = (
    "Kept 2 hook entries in ~/.claude/settings.json under PostToolUse/Bash (command: echo "
    "[REDACTED]): they match test/hookpkg's PreToolUse/Bash entry, but APM has no record of "
    "writing them under PostToolUse (they may be yours), and they can still run. If you do "
    "not want them to run, remove them from that file."
)


@pytest.mark.parametrize("operation", ["uninstall", "deny+install"])
def test_two_moved_entries_printed_alike_are_counted_in_one_line(
    tmp_path: Path, apm_binary_path: Path, operation: str
) -> None:
    """Masking prints both moved entries alike: the one line says there are two."""
    moved = MovedWorld(tmp_path, apm_binary_path, package=_masked_package)
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert len(moved.hooks()[_FROM]) == 2  # positive control: both entries are deployed
    _move_copies(moved, 2)
    entries = moved.hooks()[_TO]

    if operation == "uninstall":
        rc, out = moved.run("uninstall", "-g", moved.dep)
    else:
        moved.deny()
        rc, out = moved.run("install", "-g")

    assert rc == 0, out
    final = json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]
    assert final == {_TO: entries}  # both stay where the user put them
    assert out.count(_MASKED) == 1, out
    assert "Kept a hook entry" not in out, out


def test_a_moved_entry_stays_named_after_its_package_updates(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The update keeps the moved entry's record: a later deny and uninstall still name it."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    repository = moved.world.repos["hookpkg"]
    update = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo updated-hook"}]}
    write(
        repository.worktree / ".apm" / "hooks" / "hookpkg.json",
        json.dumps({"hooks": {_FROM: [update]}}),
    )
    moved.world.factory.commit(repository, message="update")

    rc, updated = moved.run("install", "-g", "--update")
    assert rc == 0, updated
    assert "echo updated-hook" in json.dumps(moved.hooks()[_FROM])  # positive control
    moved.deny()
    rc, denied = moved.run("install", "-g")
    assert rc == 0, denied
    rc, removed = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, removed
    final = json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]
    assert final == {_TO: [entry]}  # only the moved entry is left, as the user put it
    for out in (updated, denied, removed):
        assert out.count(_MOVED) == 1, out


def test_a_moved_entry_stays_named_after_an_approved_install_redeploys_its_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The redeploy records the original again; the moved copy's kept record stays its own."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    rc, approved = moved.run("install", "-g")
    assert rc == 0, approved
    assert _COMMAND in json.dumps(moved.hooks()[_FROM])  # positive control: redeployed
    moved.deny()
    rc, denied = moved.run("install", "-g")
    assert rc == 0, denied
    rc, removed = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, removed
    final = json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]
    assert final == {_TO: [entry]}  # the redeployed copy retired, the moved one kept as is
    for out in (approved, denied, removed):
        assert out.count(_MOVED) == 1, out


def test_an_entry_moved_back_after_an_approved_redeploy_is_never_named_as_moved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the kept record takes the copy moved back, not the user's own elsewhere."""
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    settings["hooks"][_FROM].append(settings["hooks"].pop(_TO)[0])  # moved back
    settings["hooks"]["Stop"] = [copy.deepcopy(entry)]  # the user's own copy elsewhere
    write(moved.config, json.dumps(settings, indent=2) + "\n")
    moved.deny()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert "under Stop" not in out, out
    assert json.loads(moved.config.read_text(encoding="utf-8"))["hooks"]["Stop"] == [entry]


def test_an_edited_entry_stays_named_once_after_an_approved_install_redeploys_its_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: an edited copy next to the redeployed one is named once, never as moved."""
    world = MovedWorld(tmp_path, apm_binary_path)
    world.install()
    edited = world.edit_in_place()
    rc, approved = world.run("install", "-g")
    assert rc == 0, approved
    world.deny()

    rc, denied = world.run("install", "-g")

    assert rc == 0, denied
    assert json.loads(world.config.read_text(encoding="utf-8"))["hooks"] == {_FROM: [edited]}
    assert denied.count("PreToolUse/Bash entry") == 1, denied
    assert "it differs from what APM deployed" in denied, denied
    assert "under PostToolUse" not in denied, denied


_MOVED_BACK = (
    "Kept a hook entry in .claude/settings.json in test/hookpkg's former PreToolUse/Bash "
    "slot (command: echo moved-hook): APM has no record of writing this entry (it may be "
    "yours), and it can still run. If you do not want it to run, remove it from that file."
)


def _redeployed_then_denied(world: MovedWorld) -> None:
    """An approved install redeploys the package entry; a denied one then retires it."""
    rc, out = world.run("install", "-g")
    assert rc == 0, out
    assert _COMMAND in json.dumps(world.hooks()[_FROM])  # positive control: redeployed
    world.deny()
    rc, out = world.run("install", "-g")
    assert rc == 0, out


def test_a_copy_moved_back_after_a_denied_install_is_named_and_the_uninstall_finishes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The kept record never proves and never blocks: the copy moved back is named, exit 0.

    Its only record is the kept one left after the retire, so APM cannot prove it
    wrote this copy: the uninstall keeps it, names it once and removes the package.
    """
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    _redeployed_then_denied(moved)
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    settings["hooks"][_FROM] = [settings["hooks"].pop(_TO)[0]]  # moved back unchanged
    write(moved.config, json.dumps(settings, indent=2) + "\n")

    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    assert out.count(_MOVED_BACK) == 1, out
    assert "Cannot remove" not in out, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    assert settings["hooks"] == {_FROM: [entry]}
    assert settings["theme"] == "dark"
    assert moved.dep not in moved.declared()
    assert not moved.sidecar.exists() or "hookpkg" not in moved.sidecar.read_text(encoding="utf-8")
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    assert not [text for text in _NAMED if text in out], out


def test_an_edited_copy_whose_only_record_is_kept_refuses_until_restored_as_printed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: an edited copy still refuses; restored as printed, the uninstall finishes."""
    world = MovedWorld(tmp_path, apm_binary_path)
    deployed = world.install()
    world.edit_in_place()
    _redeployed_then_denied(world)
    before = world.config.read_bytes()
    rc, out = world.run("uninstall", "-g", world.dep)
    assert rc == 1, out
    assert world.config.read_bytes() == before
    assert _REFUSED in out, out
    printed = _REMEDY.search(out)
    assert printed, out
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    settings["hooks"][_FROM] = [deployed]  # restored
    write(world.config, json.dumps(settings, indent=2) + "\n")
    argv = shlex.split(printed.group(2))
    assert argv[0] == "apm", argv

    rc, out = world.run(*argv[1:])

    assert rc == 0, out
    assert "Cannot remove" not in out, out
    assert world.dep not in world.declared()
    assert json.loads(world.config.read_text(encoding="utf-8"))["hooks"] == {_FROM: [deployed]}


_FORMER_SLOT = (
    "former PreToolUse/Bash slot (command: echo moved-hook): APM has no record of writing "
    "this entry (it may be yours), and it can still run."
)


@pytest.mark.parametrize("last", ["install", "uninstall"])
def test_the_users_copy_in_the_moved_entrys_former_slot_is_never_removed(
    tmp_path: Path, apm_binary_path: Path, last: str
) -> None:
    """The record a denied install keeps for a moved entry never proves a later copy.

    The user adds an identical entry back under the recorded event: APM never
    wrote it, so the next install or uninstall keeps it and names it, exit 0.
    """
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    moved.deny()
    rc, out = moved.run("install", "-g")
    assert rc == 0, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    settings["hooks"][_FROM] = [copy.deepcopy(entry)]  # the user's own copy
    write(moved.config, json.dumps(settings, indent=2) + "\n")

    rc, out = moved.run(
        *(("install", "-g") if last == "install" else ("uninstall", "-g", moved.dep))
    )

    assert rc == 0, out
    settings = json.loads(moved.config.read_text(encoding="utf-8"))
    assert settings["hooks"] == {_TO: [entry], _FROM: [entry]}, out
    assert settings["theme"] == "dark"
    assert "Retired" not in out and "Cleaned up" not in out, out
    records = moved.sidecar.read_text(encoding="utf-8") if moved.sidecar.exists() else ""
    assert out.count(_FORMER_SLOT) == 1, (out, records)
    assert "differs from what APM deployed" not in out, (out, records)  # no edit was shown
