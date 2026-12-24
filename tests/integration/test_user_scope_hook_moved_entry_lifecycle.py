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
whichever event it sits under. An entry edited in place, not moved, is named
on every later command once a retire leaves it; an uninstall of it refuses
and changes nothing, as for any edited entry.
CELL: OP=uninstall|deny+install|install|dry-run|update SRC=git PRIM=hook(merged, inline)
SCOPE=user STATE=moved-event TGT=claude
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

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
    settings = json.loads(world.config.read_text(encoding="utf-8"))
    (edited,) = settings["hooks"][_FROM]
    edited["hooks"][0]["command"] = "echo moved-hook --edited"
    write(world.config, json.dumps(settings, indent=2) + "\n")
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
    assert "APM cannot prove it wrote it" in out, out


def _two_event_package(root: Path, name: str) -> None:
    """The same hook entry, deployed under two events."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]}
    hooks = {"hooks": {_FROM: [entry], _TO: [copy.deepcopy(entry)]}}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps(hooks))


def test_an_edited_copy_is_named_under_either_event_of_a_two_event_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The copy whose record the sidecar lists first is edited: it is named, not dropped."""
    world = MovedWorld(tmp_path, apm_binary_path, package=_two_event_package)
    world.install()
    first = next(iter(json.loads(world.sidecar.read_text(encoding="utf-8"))))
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
