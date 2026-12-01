"""Hook entries APM cannot prove it wrote are kept AND named (#5559).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
when a package stops shipping a hook (install) or is removed (uninstall) and
APM cannot prove a remaining merged entry is its own, because the user edited
it or the apm-hooks.json record is missing, recreated without it or
unreadable, APM keeps the entry and prints one warning naming the config file,
the package and the entry's current command; every other byte is unchanged
(source: #5559 apm-scope:v1 records, amended for uninstall).
CELL: OP={install(drop-hook),uninstall(S3)} (the R94b uninstall refusal cells live with #5602) PRIM=hook(merged) SCOPE={project,user}
TGT=_MERGE_HOOK_TARGETS PROV={apm-edited,sidecar-missing,sidecar-recreated,sidecar-corrupt}
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
        "P-OWN-neutral-hook-contract",
        "P-INV-I7",
        "P-INV-I9",
    ),
]

_USER_TARGETS = [
    name
    for name in sorted(_MERGE_HOOK_TARGETS)
    if KNOWN_TARGETS[name].user_supported
    and "hooks" not in KNOWN_TARGETS[name].unsupported_user_primitives
]
_CELLS = [
    *((target, "project") for target in sorted(_MERGE_HOOK_TARGETS)),
    *((target, "user") for target in _USER_TARGETS),
]
_REMEDY = (
    "Remove it yourself if it is no longer wanted, or restore the deployed entry so the next "
    "install retires it."
)
_FILE_REMEDY = "Remove any hook entry you no longer want from it yourself."


def _hook_package(root: Path, name: str = "p") -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
            }
        ]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")
    # A non-hook primitive too, so every target records a lock row and uninstall
    # reconciles it (antigravity hooks alone record none, #5570).
    write(root / ".apm" / "instructions" / f"{name}.instructions.md", "---\n---\nKeep.\n")


def _drop_hooks(root: Path) -> None:
    shutil.rmtree(root / ".apm" / "hooks")


@dataclass
class _Scoped:
    """One hooked package installed for one target at one scope."""

    world: ReplayWorld
    target: str
    user: bool
    package: Path
    spec: str

    @classmethod
    def create(cls, tmp_path: Path, apm_binary_path: Path, target: str, scope: str):
        world = ReplayWorld.create(tmp_path, apm_binary_path)
        user = scope == "user"
        base = world.isolated.package_root if user else world.project / "vendor"
        package = base / "p"
        spec = str(package) if user else "./vendor/p"
        scoped = cls(world, target, user, package, spec)
        _hook_package(package)
        scoped.config.parent.mkdir(parents=True, exist_ok=True)
        scoped.manifest([spec])
        scoped.apm("install")
        assert "p.sh" in scoped.config.read_text(encoding="utf-8"), "the hook did not deploy"
        return scoped

    @property
    def root_dir(self) -> str:
        profile = KNOWN_TARGETS[self.target]
        return (profile.user_root_dir or profile.root_dir) if self.user else profile.root_dir

    @property
    def shown(self) -> str:
        return f"{self.root_dir}/{_MERGE_HOOK_TARGETS[self.target].config_filename}"

    @property
    def base(self) -> Path:
        return self.world.isolated.home if self.user else self.world.project

    @property
    def config(self) -> Path:
        return self.base / self.shown

    @property
    def sidecar(self) -> Path:
        return self.config.parent / "apm-hooks.json"

    def manifest(self, deps: list[str]) -> None:
        path = (self.world.isolated.config_root if self.user else self.world.project) / "apm.yml"
        dump_yaml(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": [self.target],
                "dependencies": {"apm": deps},
                "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
            },
            path,
        )

    def apm(self, *args: str):
        if self.user:
            return self.world.apm(*args[:1], "-g", *args[1:], cwd=self.world.isolated.home)
        return self.world.apm(*args)

    def edit_entry(self) -> None:
        """Edit the deployed entry's command, as a user tuning the hook would (R94 S2)."""
        doc = json.loads(self.config.read_text(encoding="utf-8"))

        def walk(node) -> bool:
            if isinstance(node, dict):
                if isinstance(node.get("command"), str) and "p.sh" in node["command"]:
                    node["command"] += " --strict"
                    return True
                return any(walk(value) for value in node.values())
            return isinstance(node, list) and any(walk(value) for value in node)

        assert walk(doc), "no APM entry to edit"
        self.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _assert_named_once(result, subject: str, remedy: str = _REMEDY) -> str:
    """Exit 0 and exactly one [!] line starting with *subject* that carries *remedy*."""
    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(subject) == 1, text
    start = text.index(subject)
    assert "[!]" in text[max(0, start - 40) : start], text
    tail = text[start:]
    assert remedy in tail.split(" Kept ", 1)[0], text
    return tail


def _file_line(cell: _Scoped, state: str) -> str:
    return (
        f"Kept the hook entries in {cell.shown}: {cell.root_dir}/apm-hooks.json {state}, so APM "
        f"cannot prove which hook entries APM wrote in {cell.shown}; all kept."
    )


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_install_names_an_edited_entry_it_keeps(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """A dropped hook whose entry the user edited stays, named once with its command."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    before = cell.config.read_bytes()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    tail = _assert_named_once(result, f"Kept a hook entry in {cell.shown} that matches p's former ")
    assert "--strict)" in tail.split(":", 1)[0] + tail, _text(result)
    # R134: the claim stays, so the next install names it again until resolved.
    assert "p.sh" in cell.sidecar.read_text(encoding="utf-8")
    again = cell.apm("install")
    _assert_named_once(again, f"Kept a hook entry in {cell.shown} that matches p's former ")
    assert cell.config.read_bytes() == before


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_install_names_an_entry_whose_ownership_record_is_deleted(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """Without apm-hooks.json the entry cannot be proven APM's: it stays, named once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.sidecar.unlink()
    before = cell.config.read_bytes()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    _assert_named_once(result, _file_line(cell, "is missing"), _FILE_REMEDY)


def test_unedited_entry_is_retired_without_a_notice(tmp_path: Path, apm_binary_path: Path) -> None:
    """S1 control: the proven entry goes, the user's keys and entries stay, nothing is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc["model"] = "mine"
    doc["hooks"]["Stop"] = [{"matcher": "Mine", "hooks": [{"type": "command", "command": "true"}]}]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    after = json.loads(cell.config.read_text(encoding="utf-8"))
    assert after["model"] == "mine" and after["hooks"] == {"Stop": doc["hooks"]["Stop"]}
    assert "Kept " not in _text(result), _text(result)


def _add_twin(cell: _Scoped) -> dict:
    """The user's byte-identical, unmarked copy of the deployed entry."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    twin = json.loads(json.dumps(doc["hooks"]["PreToolUse"][0]))
    doc["hooks"]["PreToolUse"].append(twin)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return twin


def test_a_users_twin_of_a_retired_entry_survives_and_is_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """F: only the proven copy is removed; the user's identical twin stays and is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    twin = _add_twin(cell)

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [twin]
    _assert_named_once(
        result, "Kept a hook entry in .claude/settings.json that matches p's former PreToolUse/Bash"
    )


@pytest.mark.parametrize("op", ["install", "uninstall"])
def test_an_entry_the_user_deleted_is_not_named(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    """S3: an entry the user deleted is gone; its record retires and nothing is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc["hooks"].pop("PreToolUse")
    doc["hooks"]["Stop"] = [{"matcher": "Mine", "hooks": [{"type": "command", "command": "true"}]}]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    before = cell.config.read_bytes()

    if op == "install":
        _drop_hooks(cell.package)
        result = cell.apm("install")
    else:
        result = cell.apm("uninstall", cell.spec)

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    assert cell.config.read_bytes() == before
    sidecar = cell.sidecar.read_text(encoding="utf-8") if cell.sidecar.exists() else ""
    assert "p.sh" not in sidecar, sidecar


def test_metadata_naming_a_script_is_not_attributed(tmp_path: Path, apm_binary_path: Path) -> None:
    """A user entry whose env metadata mentions the package's script runs nothing of it."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    deployed = doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    mine = {"type": "command", "command": "true", "env": {"command": deployed}}
    doc["hooks"]["Stop"] = [{"matcher": "Mine", "hooks": [mine]}]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    cell.sidecar.unlink()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    _assert_named_once(result, _file_line(cell, "is missing"), _FILE_REMEDY)
    assert "(command: true)" not in _text(result), _text(result)


def test_a_sidecar_recreated_by_a_sibling_still_names_the_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A hooked sibling rewrites apm-hooks.json without p's record: p's entry is still named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    _hook_package(world.project / "vendor" / "k", "k")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/k"])
    cell.apm("install")
    cell.sidecar.unlink()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert "k.sh" in cell.sidecar.read_text(encoding="utf-8")
    assert "p.sh" in cell.config.read_text(encoding="utf-8")
    _assert_named_once(result, _file_line(cell, "has no record of it"), _FILE_REMEDY)


def test_a_corrupt_sidecar_names_the_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    """An unreadable apm-hooks.json proves nothing: the entry stays and is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.sidecar.write_text("{not json", encoding="utf-8")
    before = cell.config.read_bytes()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    _assert_named_once(result, _file_line(cell, "is unreadable"), _FILE_REMEDY)


def _commands(config: Path) -> list[str]:
    """Every hook command string in *config*, parsed (JSON text escapes the quotes)."""

    def walk(node) -> list[str]:
        if isinstance(node, dict):
            own = [node["command"]] if isinstance(node.get("command"), str) else []
            return own + [found for value in node.values() for found in walk(value)]
        return [found for value in node for found in walk(value)] if isinstance(node, list) else []

    return walk(json.loads(config.read_text(encoding="utf-8")))


def _edited_p(config: Path) -> list[str]:
    return [command for command in _commands(config) if command.endswith('p.sh" --strict')]


def _forget_package(project: Path, key: str) -> None:
    """Drop *key*'s lock row and ledger ownership, leaving its hook entries as they are.

    The state an older APM left after removing a package whose edited hook entry it kept.
    """
    path = project / "apm.lock.yaml"
    lock = load_yaml(path)
    before = len(lock["dependencies"])
    lock["dependencies"] = [row for row in lock["dependencies"] if row.get("local_path") != key]
    assert len(lock["dependencies"]) == before - 1, lock["dependencies"]
    rows = []
    for row in lock.get("deployments") or []:
        owners = [owner for owner in row.get("owners") or [] if owner != key]
        if owners:
            row["owners"] = owners
            if row.get("active_owner") == key:
                row["active_owner"] = owners[-1]
            rows.append(row)
    lock["deployments"] = rows
    dump_yaml(lock, path)


def _retained_world(tmp_path: Path, apm_binary_path: Path, slot: str = "own") -> _Scoped:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    k = world.project / "vendor" / "k"
    _hook_package(k, "k")
    if slot == "own":  # k on Write; "same" leaves k on p's Bash slot (R179)
        hook = k / ".apm" / "hooks" / "k.json"
        hook.write_text(hook.read_text(encoding="utf-8").replace('"Bash"', '"Write"'), "utf-8")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/k"])
    cell.apm("install")
    cell.edit_entry()
    cell.manifest(["./vendor/k"])
    return cell


@pytest.mark.parametrize("slot", ["own", "same"])
@pytest.mark.parametrize("retained_by", ["orphan-install", "older-apm"])
def test_a_retained_edited_entry_never_blocks_an_unrelated_uninstall(
    tmp_path: Path, apm_binary_path: Path, retained_by: str, slot: str
) -> None:
    """#5602 review: the uninstall preflight judges only this run's removals.

    p's edited entry outlived p's removal: kept by the orphan install (#5559 /
    #5660), or left by an older APM that dropped p's lock row. Uninstalling k
    later removes k, keeps p's entry byte-identical, and never refuses over it,
    even when k shares p's event + matcher slot: p's record runs the entry's
    script, so it is never k's candidate (R179, red at e3d8b51a).
    """
    cell = _retained_world(tmp_path, apm_binary_path, slot)
    if retained_by == "orphan-install":
        cell.apm("install")
    else:
        _forget_package(cell.world.project, "./vendor/p")
    retained = _edited_p(cell.config)
    assert len(retained) == 1, _commands(cell.config)

    result = cell.apm("uninstall", "./vendor/k")

    assert result.returncode == 0, _text(result)
    assert not [command for command in _commands(cell.config) if "k.sh" in command]
    assert _edited_p(cell.config) == retained, _commands(cell.config)
    assert "Cannot remove" not in _text(result), _text(result)


def test_a_drop_never_names_another_owners_edited_entry_in_its_slot(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R179 install-drop parity (red at e3d8b51a): k drops its hook from p's Bash slot.

    p's edited entry runs p's recorded script, so it is neither removed nor named
    as k's; k's proven entry goes.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    k = world.project / "vendor" / "k"
    _hook_package(k, "k")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/k"])
    cell.apm("install")
    cell.edit_entry()
    edited = _edited_p(cell.config)
    assert len(edited) == 1, _commands(cell.config)

    _drop_hooks(k)
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert _edited_p(cell.config) == edited, _commands(cell.config)
    assert not [command for command in _commands(cell.config) if "k.sh" in command]
    assert "k's former" not in _text(result), _text(result)


def test_an_unrecorded_entry_in_the_removed_owners_slot_still_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R179 keeps S2: an unmarked entry no record claims, in k's slot, is k's candidate.

    Beside p's retained edited entry (never k's), uninstalling k refuses over the
    user's own Bash entry only, names it once, and changes nothing.
    """
    cell = _retained_world(tmp_path, apm_binary_path, "same")
    cell.apm("install")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./tools/mine.sh"}]}
    doc["hooks"]["PreToolUse"].append(mine)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    before = cell.config.read_bytes()

    result = cell.world.apm("uninstall", "./vendor/k", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Cannot remove") == 1, text
    assert "k's former PreToolUse/Bash" in text and "mine.sh" in text, text
    assert "p.sh" not in text, text
    assert cell.config.read_bytes() == before


def _env_hook_package(root: Path, name: str) -> None:
    """A hook run through a shared interpreter word (/usr/bin/env), as p and k both do."""
    _hook_package(root, name)
    hook = root / ".apm" / "hooks" / f"{name}.json"
    text = hook.read_text(encoding="utf-8").replace('"bash ./', '"/usr/bin/env bash ./')
    hook.write_text(text, encoding="utf-8")


def _drop_records(sidecar: Path, needle: str) -> None:
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    for event, rows in doc.items():
        if isinstance(rows, list):
            doc[event] = [row for row in rows if needle not in json.dumps(row)]
    sidecar.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def test_a_shared_interpreter_word_never_narrows_an_unrecorded_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R179 (AUD): no record of k is left (S4), k's edited entry still runs k.sh, and p's
    record in the same slot shares only /usr/bin/env with it. A shared interpreter is not
    another owner's script: uninstalling k refuses (exit 1), names the entry once, and
    leaves the config and k.sh in place, never a hook running a deleted script."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _env_hook_package(cell.package, "p")
    _env_hook_package(world.project / "vendor" / "k", "k")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/k"])
    cell.apm("install")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    for row in doc["hooks"]["PreToolUse"]:
        for handler in row["hooks"]:
            if "k.sh" in handler["command"]:
                handler["command"] += " --strict"
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    _drop_records(cell.config.parent / "apm-hooks.json", "k.sh")
    scripts = sorted(cell.config.parent.rglob("k.sh"))
    assert scripts, "k's script was not deployed"
    before = cell.config.read_bytes()

    result = cell.world.apm("uninstall", "./vendor/k", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Cannot remove") == 1, text
    assert "k.sh" in text and "p.sh" not in text, text
    assert cell.config.read_bytes() == before
    assert all(path.is_file() for path in scripts), "a script a kept entry runs was deleted"
