"""A user-scope hook entry APM cannot prove it wrote stays and is named truthfully (R163b).

PROMISE: P-LAW-ownership.preserve_unowned -- ``~/.claude/settings.json`` can hold
two byte-identical copies of one inline package hook while the hook sidecar
proves only one copy is APM's (an older release recorded the bare leaf marker
next to the full one, or kept only the leaf). Uninstall removes the proven
copy, keeps the other one, exits 0 and names it: the file, that it still runs,
and one manual step. The line says "edited" only when a comparison shows an
edit, and names the other install scope only when that scope's lockfile exists.
CELL: OP=uninstall|install SRC=git PRIM=hook(merged, inline) SCOPE=user
STATE=both-markers|leaf-only TGT=claude
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I1", "P-INV-I5"),
]

_EVENT = "PreToolUse"
_COMMAND = "echo twin-notice-hook"
_SHOWN = ".claude/settings.json"
_SHARED_CLAUSE = "the other install scope still uses this file"


def _inline_package(
    root: Path, name: str, commands: tuple[str, ...] = (_COMMAND,), matchers: tuple[str, ...] = ()
) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    matchers = matchers or ("Bash",) * len(commands)
    entries = [
        {"matcher": m, "hooks": [{"type": "command", "command": c}]}
        for m, c in zip(matchers, commands, strict=True)
    ]
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {_EVENT: entries}}))


def _flat(text: str) -> str:
    return " ".join(text.split())


def _line(count: int = 1, marker: str = "hookpkg") -> str:
    if count == 1:
        return (
            f"Kept an entry in .claude/settings.json: it matches {marker}'s hook, but APM cannot "
            "show who wrote this copy (it may be yours), and it still runs. If you do not want "
            "it to run, remove the matching entry from .claude/settings.json."
        )
    return (
        f"Kept {count} entries in .claude/settings.json: they match {marker}'s hook, but APM "
        "cannot show who wrote these copies (they may be yours), and they still run. If you do "
        "not want them to run, remove the matching entries from .claude/settings.json."
    )


def _slot_line(command: str, owner: str = "test/hookpkg") -> str:
    return (
        f"Kept a hook entry in .claude/settings.json in {owner}'s former PreToolUse/Bash slot "
        f"(command: {command}): APM has no record of writing this entry (it may be yours), and "
        "it can still run. If you do not want it to run, remove it from that file."
    )


# The marker the record names: the bare leaf when one is recorded, else the full one.
_MARKER = {"both": "hookpkg", "leaf": "hookpkg", "one": "test/hookpkg"}


class TwinWorld:
    """One inline hook package installed at user (or project) scope, then given twins."""

    def __init__(
        self,
        tmp_path: Path,
        apm_binary_path: Path,
        *,
        user: bool = True,
        commands: tuple[str, ...] = (_COMMAND,),
        matchers: tuple[str, ...] = (),
    ) -> None:
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = self.world.isolated.home
        self.user = user
        self.cwd = self.home if user else self.world.project
        self.dep = self.world.publish(
            "hookpkg", lambda root, name: _inline_package(root, name, commands, matchers)
        )
        dump_yaml(
            {
                "name": "user" if user else "proj",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [self.dep]},
                "executables": {"allow": {self.dep: {"hooks": True}}},
            },
            (self.world.isolated.config_root if user else self.cwd) / "apm.yml",
        )
        self.config = self.cwd / _SHOWN
        self.sidecar = self.config.parent / _APM_HOOKS_SIDECAR
        assert _MERGE_HOOK_TARGETS["claude"].config_filename == self.config.name

    def scoped(self, *args: str) -> tuple[str, ...]:
        return (*args, "-g") if self.user else args

    def apm(self, *args: str, expect: int | None = 0):
        return self.world.apm(*args, cwd=self.cwd, expect=expect)

    def run(self, *args: str):
        result = self.apm(*args, expect=None)
        return result.returncode, _flat(result.stdout + "\n" + result.stderr)

    def entries(self) -> list[dict]:
        return json.loads(self.config.read_text(encoding="utf-8"))["hooks"].get(_EVENT, [])

    def make_twin(self, state: str, *, copies: int = 2, edit: bool = False) -> dict:
        """Write *copies* identical entries; return the settings expected after the cleanup.

        The sidecar records, for that one content: ``both`` the leaf marker and the
        full marker (an older release, then a plain install); ``leaf`` only the leaf
        marker (an older release, then approve and deny); ``one`` only the full
        marker (an older release that wrote no record for the copy, or the user's
        own copy). *edit* changes the recorded copy instead, so a comparison shows
        the edit. The proven copy goes; every other copy stays.
        """
        settings = json.loads(self.config.read_text(encoding="utf-8"))
        (entry,) = settings["hooks"][_EVENT]
        if edit:
            entry = copy.deepcopy(entry)
            entry["hooks"][0]["command"] = _COMMAND + " --edited"
        settings["hooks"][_EVENT] = [copy.deepcopy(entry) for _ in range(copies)]
        settings["theme"] = "dark"  # a user key the cleanup must keep
        write(self.config, json.dumps(settings, indent=2) + "\n")
        sidecar = json.loads(self.sidecar.read_text(encoding="utf-8"))
        (record,) = sidecar[_EVENT]
        assert record["_apm_source"] == self.dep
        leaf = dict(record, _apm_source="hookpkg")
        sidecar[_EVENT] = {"both": [leaf, record], "leaf": [leaf], "one": [record]}[state]
        write(self.sidecar, json.dumps(sidecar, indent=2) + "\n")
        expected = copy.deepcopy(settings)
        expected["hooks"][_EVENT] = settings["hooks"][_EVENT][: copies if edit else copies - 1]
        return expected


@pytest.mark.parametrize("state", ["both", "leaf", "one"])
def test_uninstall_keeps_the_unproven_copy_and_says_it_still_runs(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control: the install deployed one entry
    expected = twin_world.make_twin(state)
    assert len(twin_world.entries()) == 2

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 0, out
    assert json.loads(twin_world.config.read_text(encoding="utf-8")) == expected
    assert out.count(_line(1, _MARKER[state])) == 1, out
    assert "edited since APM deployed it" not in out
    assert _SHARED_CLAUSE not in out
    assert "holds no hooks" not in out


@pytest.mark.parametrize("state", ["both", "one"])
def test_three_copies_name_every_copy_left_and_the_printed_step_clears_them(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    """Three identical copies (``one``: two of them the user's own): one is proven, two stay."""
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control
    expected = twin_world.make_twin(state, copies=3)

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 0, out
    assert json.loads(twin_world.config.read_text(encoding="utf-8")) == expected
    assert len(twin_world.entries()) == 2
    assert out.count(_line(2, _MARKER[state])) == 1, out
    # The printed step, done by hand: remove the matching entries from the file.
    settings = json.loads(twin_world.config.read_text(encoding="utf-8"))
    settings["hooks"][_EVENT] = [
        e for e in settings["hooks"][_EVENT] if e["hooks"][0]["command"] != _COMMAND
    ]
    write(twin_world.config, json.dumps(settings, indent=2) + "\n")
    assert twin_world.entries() == []

    rc, out = twin_world.run("install", "-g")

    assert rc == 0, out
    assert twin_world.entries() == []
    assert "Kept" not in out, out


def test_an_edited_entry_with_no_other_scope_is_still_refused_never_called_a_copy(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    """A real edit (the recorded bytes differ) keeps today's refusal; the twin line is not used."""
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control
    twin_world.make_twin("one", copies=1, edit=True)
    before = twin_world.config.read_bytes()

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 1, out
    assert twin_world.config.read_bytes() == before
    assert "APM cannot prove it wrote it" in out, out
    assert "APM cannot show who wrote" not in out
    assert "Kept" not in out


def test_project_scope_names_the_unrecorded_copy(tmp_path: Path, apm_binary_path: Path) -> None:
    twin = TwinWorld(tmp_path, apm_binary_path, user=False)
    twin.apm("install")
    assert len(twin.entries()) == 1  # positive control
    expected = twin.make_twin("one")

    rc, out = twin.run("uninstall", twin.dep)

    assert rc == 0, out
    assert json.loads(twin.config.read_text(encoding="utf-8")) == expected
    assert out.count(_line(1, "test/hookpkg")) == 1, out
    assert _SHARED_CLAUSE not in out


def test_uninstall_names_a_copy_no_record_names_after_the_record_was_retired(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """State 2: a deny and install retired the record and left an identical copy (R163b)."""
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control
    settings = twin_world.config.read_text(encoding="utf-8")
    write(twin_world.sidecar, "{}\n")  # the record went with the retired copy

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 0, out
    assert twin_world.config.read_text(encoding="utf-8") == settings
    assert out.count(_line(1, "test/hookpkg")) == 1, out
    assert out.count("Kept") == 1, out
    assert _SHARED_CLAUSE not in out
    assert len(twin_world.entries()) == 1  # the count printed is every unmarked copy left


def test_uninstall_names_only_the_entry_no_record_names(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two hooks, one still recorded: the recorded one goes silently, the other is named."""
    other = "echo twin-notice-other"
    twin = TwinWorld(tmp_path, apm_binary_path, commands=(_COMMAND, other))
    twin.apm("install", "-g")
    assert len(twin.entries()) == 2  # positive control
    sidecar = json.loads(twin.sidecar.read_text(encoding="utf-8"))
    sidecar[_EVENT] = [r for r in sidecar[_EVENT] if r["hooks"][0]["command"] == _COMMAND]
    write(twin.sidecar, json.dumps(sidecar, indent=2) + "\n")
    (leftover,) = [e for e in twin.entries() if e["hooks"][0]["command"] == other]

    rc, out = twin.run("uninstall", "-g", twin.dep)

    assert rc == 0, out
    assert twin.entries() == [leftover]
    assert other in twin.config.read_text(encoding="utf-8")
    assert out.count(_slot_line(other)) == 1, out
    assert out.count("Kept") == 1, out


@pytest.mark.parametrize("matcher", ["Bash", "Edit"], ids=["same-slot", "other-slot"])
def test_deny_and_install_name_the_entry_no_record_names_once(
    tmp_path: Path, apm_binary_path: Path, matcher: str
) -> None:
    """State 2 through deny and install: the unrecorded entry stays and is named once."""
    other = "echo twin-notice-other"
    twin = TwinWorld(
        tmp_path, apm_binary_path, commands=(_COMMAND, other), matchers=("Bash", matcher)
    )
    twin.apm("install", "-g")
    assert len(twin.entries()) == 2  # positive control
    sidecar = json.loads(twin.sidecar.read_text(encoding="utf-8"))
    sidecar[_EVENT] = [r for r in sidecar[_EVENT] if r["hooks"][0]["command"] == _COMMAND]
    write(twin.sidecar, json.dumps(sidecar, indent=2) + "\n")
    rc, out = twin.run("deny", "-g", twin.dep)
    assert rc == 0, out

    rc, out = twin.run("install", "-g")

    assert rc == 0, out
    assert [e["hooks"][0]["command"] for e in twin.entries()] == [other]
    assert _COMMAND not in twin.config.read_text(encoding="utf-8")
    assert out.count("Kept hook entry .claude/settings.json: PreToolUse") == 1, out
    assert "cannot show who wrote" not in out, out


@pytest.mark.parametrize("user", [True, False], ids=["user-scope", "project-scope"])
def test_the_users_own_different_hook_in_the_same_slot_is_not_called_a_copy(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """A user's own hook on the package hook's matcher is not the package's: no copy line."""
    twin = TwinWorld(tmp_path, apm_binary_path, user=user)
    twin.apm(*twin.scoped("install"))
    settings = json.loads(twin.config.read_text(encoding="utf-8"))
    (entry,) = settings["hooks"][_EVENT]
    own = copy.deepcopy(entry)
    own["hooks"][0]["command"] = "echo my-own-hook"
    settings["hooks"][_EVENT].append(own)
    write(twin.config, json.dumps(settings, indent=2) + "\n")

    rc, out = twin.run(*twin.scoped("uninstall", twin.dep))

    assert rc == 0, out
    assert twin.entries() == [own]
    assert out.count("Kept") == 1, out
    assert out.count(_slot_line("echo my-own-hook")) == 1, out
    for false_claim in ("matches", "edited since", "copy"):
        assert false_claim not in out, out


def test_an_ordinary_uninstall_names_no_kept_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 0, out
    assert not twin_world.config.exists()  # it held only the package's hook
    assert "Kept" not in out, out


def test_reapproving_after_a_deny_adds_no_identical_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Deny, install, approve, install: never more copies of the hook than before the deny."""
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control
    twin_world.make_twin("both")
    before_deny = len(twin_world.entries())

    for args in (
        ("deny", "-g", twin_world.dep),
        ("install", "-g"),
        ("approve", "-g", twin_world.dep),
        ("install", "-g"),
    ):
        rc, out = twin_world.run(*args)

        assert rc == 0, out
        assert len(twin_world.entries()) <= before_deny, (args, out)
    settled = twin_world.config.read_bytes()

    rc, out = twin_world.run("install", "-g")

    assert rc == 0, out
    assert twin_world.config.read_bytes() == settled  # a further install adds none


@pytest.mark.parametrize(
    "group",
    [{"matcher": "Bash", "hooks": None}, {"matcher": "Bash", "hooks": [{"command": 7}]}],
    ids=["null-hooks", "numeric-command"],
)
def test_a_malformed_hook_source_is_named_unchecked_and_uninstall_completes(
    tmp_path: Path, apm_binary_path: Path, group: dict
) -> None:
    """A hook source APM cannot render names the package as unchecked; removal goes on."""
    twin_world = TwinWorld(tmp_path, apm_binary_path)
    twin_world.apm("install", "-g")
    assert len(twin_world.entries()) == 1  # positive control
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo users-own"}]}
    settings = json.loads(twin_world.config.read_text(encoding="utf-8"))
    settings["hooks"][_EVENT].append(own)
    write(twin_world.config, json.dumps(settings, indent=2) + "\n")
    (source,) = (twin_world.home / ".apm" / "apm_modules").rglob("hookpkg.json")
    folder = source.parents[2]
    write(source, json.dumps({"hooks": {_EVENT: [group]}}))

    rc, out = twin_world.run("uninstall", "-g", twin_world.dep)

    assert rc == 0, out
    assert "Traceback" not in out, out
    assert not folder.exists()
    assert twin_world.entries() == [own]
    assert "cannot check its hook paths" in out, out
