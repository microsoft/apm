"""A package hook entry the user moved to another event stays and is named once.

PROMISE: P-LAW-ownership.preserve_unowned -- the user moved an inline package
hook in ``~/.claude/settings.json`` from its recorded event to another one.
APM cannot prove it wrote the moved copy (it never writes an entry under an
event its record does not name), so it never removes it; but nothing APM
leaves behind is left unnamed: every uninstall or install that keeps it names
the file, the event it sits under and the package entry it matches, once per
command, exit 0. A user's own identical copy under another event, next to the
package entry still in place, is not called a moved entry.
CELL: OP=uninstall|deny+install|install SRC=git PRIM=hook(merged, inline)
SCOPE=user STATE=moved-event TGT=claude
"""

from __future__ import annotations

import copy
import json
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

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = self.world.isolated.home
        self.dep = self.world.publish("hookpkg", _inline_package)
        dump_yaml(
            {
                "name": "user",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [self.dep]},
                "executables": {"allow": {self.dep: {"hooks": True}}},
            },
            self.world.isolated.config_root / "apm.yml",
        )
        self.config = self.home / ".claude" / "settings.json"
        self.sidecar = self.config.parent / _APM_HOOKS_SIDECAR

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


def test_deny_then_install_and_uninstall_each_name_the_moved_entry_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    moved.install()
    entry = moved.move()
    rc, out = moved.run("deny", "-g", moved.dep)
    assert rc == 0, out

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    assert moved.hooks().get(_TO) == [entry]
    assert _FROM not in moved.hooks()  # the denied hook is not deployed again
    assert out.count(_MOVED) == 1, out

    before = moved.config.read_text(encoding="utf-8")
    rc, out = moved.run("uninstall", "-g", moved.dep)

    assert rc == 0, out
    assert moved.config.read_text(encoding="utf-8") == before
    assert out.count(_MOVED) == 1, out
    assert out.count("Kept") == 1, out


def test_a_repeat_install_names_the_moved_entry_and_not_the_redeployed_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    moved = MovedWorld(tmp_path, apm_binary_path)
    deployed = moved.install()
    entry = moved.move()

    rc, out = moved.run("install", "-g")

    assert rc == 0, out
    hooks = moved.hooks()
    assert hooks[_TO] == [entry]
    assert [e["hooks"] for e in hooks[_FROM]] == [deployed["hooks"]]  # redeployed in place
    assert out.count(_MOVED) == 1, out
    assert out.count("Kept") == 1, out  # the redeployed entry is APM's: not named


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
    assert moved.hooks() == {_TO: [own]}  # the package entry went; the user's copy stayed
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
    assert moved.hooks() == {_TO: [entry, own]}
    assert out.count(_MOVED) == 1, out
    assert "my-own-hook" not in out, out
