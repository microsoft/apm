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
import sys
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

    def edit_entry(self, suffix: str = " strict") -> None:
        """Edit the deployed entry's command, as a user tuning the hook would (R94 S2)."""
        doc = json.loads(self.config.read_text(encoding="utf-8"))

        def walk(node) -> bool:
            if isinstance(node, dict):
                if isinstance(node.get("command"), str) and "p.sh" in node["command"]:
                    node["command"] += suffix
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


def _assert_command_shown(cell: _Scoped, tail: str) -> None:
    """Project cells show the edited command as written; user-scope commands carry an
    absolute script path, so #6280 masks them and no home or path fragment shows."""
    notice = tail.split("): ", 1)[0] + ")"
    if not cell.user:
        assert notice.endswith(" strict)"), tail
        return
    assert notice.endswith("(command: bash [REDACTED])"), tail
    assert " strict" not in notice, tail
    assert str(cell.world.isolated.home) not in notice, tail
    assert "/p.sh" not in notice, tail


def _assert_rerun_settled(cell: _Scoped, before: bytes, subject: str, named: int) -> None:
    """I2: a rerun exits 0, changes no config byte and names *subject* exactly *named* times.

    R134d: while the evidence persists (a kept entry still claimed, or no
    readable record while its scripts stay claimed) every run names it once;
    an entry APM never claimed is not named again.
    """
    again = cell.apm("install")
    assert again.returncode == 0, _text(again)
    assert cell.config.read_bytes() == before
    assert _text(again).count(subject) == named, _text(again)


def _claimed_scripts(cell: _Scoped) -> list[str]:
    """p's hook scripts apm.lock.yaml claims (parsed), relative to the deploy root."""
    from apm_cli.deps.lockfile import LockFile

    root = cell.world.isolated.config_root if cell.user else cell.world.project
    lock = LockFile.read(root / "apm.lock.yaml")
    assert lock is not None
    return sorted(
        path
        for dep in lock.dependencies.values()
        for path in dep.deployed_files
        if path.endswith("/p.sh")
    )


def _claimed_files(cell: _Scoped) -> list[str]:
    """Every deployed file apm.lock.yaml claims (parsed), relative to the deploy root."""
    from apm_cli.deps.lockfile import LockFile

    root = cell.world.isolated.config_root if cell.user else cell.world.project
    lock = LockFile.read(root / "apm.lock.yaml")
    assert lock is not None
    return sorted(path for dep in lock.dependencies.values() for path in dep.deployed_files)


def _assert_scripts_kept(cell: _Scoped, scripts: list[str]) -> None:
    """R94d: a kept entry still runs p's script, so it stays on disk and claimed."""
    assert scripts, "p's script was never claimed"
    assert _claimed_scripts(cell) == scripts
    assert all((cell.base / path).is_file() for path in scripts), scripts
    _assert_no_dangling(cell)


def _assert_no_dangling_script(cell: _Scoped, script: str) -> None:
    """The kept entry's command names a script that is on disk."""
    assert script in cell.config.read_text(encoding="utf-8")
    assert (cell.base / script).is_file(), script


def _assert_no_dangling(cell: _Scoped) -> None:
    """RT-HK: while the config still runs p's script, the deployed script is on disk."""
    if "p.sh" not in cell.config.read_text(encoding="utf-8"):
        return
    skip = {".apm", "apm_modules", "vendor"}
    deployed = [
        path
        for path in cell.base.rglob("p.sh")
        if "scripts" in path.parts and not skip.intersection(path.parts)
    ]
    assert deployed, "a kept hook entry runs p's script, which is gone"


def _sidecar_text(cell: _Scoped) -> str:
    return cell.sidecar.read_text(encoding="utf-8") if cell.sidecar.exists() else ""


def _file_line(cell: _Scoped, state: str) -> str:
    return (
        f"Kept the hook entries in {cell.shown}: {cell.root_dir}/apm-hooks.json {state}, so APM "
        f"cannot prove which hook entries APM wrote in {cell.shown}; all kept."
    )


def test_an_option_shaped_edit_is_kept_and_named_masked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6280: an option-shaped edit still keeps and names the entry once, masked."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.edit_entry(" --strict")
    before = cell.config.read_bytes()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    tail = _assert_named_once(result, f"Kept a hook entry in {cell.shown} that matches p's former ")
    _assert_no_dangling(cell)
    assert tail.split(": it differs", 1)[0].endswith("(command: bash [REDACTED])"), tail
    assert "--strict" not in _text(result), _text(result)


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
    _assert_no_dangling(cell)  # R94d: the edited entry still runs p's script
    _assert_command_shown(cell, tail)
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
    scripts = _claimed_scripts(cell)

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    _assert_named_once(result, _file_line(cell, "is missing"), _FILE_REMEDY)
    _assert_scripts_kept(cell, scripts)
    # Nothing is fabricated: no record of p appears where none was readable.
    assert "p.sh" not in _sidecar_text(cell)
    _assert_rerun_settled(cell, before, _file_line(cell, "is missing"), named=1)


def test_an_unrecorded_script_nothing_runs_is_not_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R94d control: no record and no entry runs p's script, so it goes and nothing is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    scripts = _claimed_scripts(cell)
    assert scripts
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc["hooks"].pop("PreToolUse")
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    cell.sidecar.unlink()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    assert _claimed_scripts(cell) == []
    assert not any((cell.base / path).exists() for path in scripts), scripts


def test_unedited_entry_is_retired_without_a_notice(tmp_path: Path, apm_binary_path: Path) -> None:
    """S1 control: the proven entry goes, the user's keys and entries stay, nothing is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    scripts = _claimed_scripts(cell)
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
    # R94d negative: nothing runs p's script any more, so it is retired and unclaimed.
    assert scripts and _claimed_scripts(cell) == []
    assert not any((cell.base / path).exists() for path in scripts), scripts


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
    subject = "Kept a hook entry in .claude/settings.json that matches p's former PreToolUse/Bash"
    _assert_named_once(result, subject)
    _assert_no_dangling(cell)  # the twin still runs p's script
    # The twin was never APM's: claiming it would make it a later deletion target.
    assert "p.sh" not in _sidecar_text(cell)
    _assert_rerun_settled(cell, cell.config.read_bytes(), subject, named=0)
    assert json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [twin]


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
    _assert_no_dangling(cell)
    _assert_rerun_settled(
        cell, cell.config.read_bytes(), _file_line(cell, "has no record of it"), named=1
    )
    assert "k.sh" in cell.sidecar.read_text(encoding="utf-8")


def test_a_corrupt_sidecar_names_the_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    """An unreadable apm-hooks.json proves nothing: the entry stays and is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.sidecar.write_text("{not json", encoding="utf-8")
    before = cell.config.read_bytes()
    scripts = _claimed_scripts(cell)

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    _assert_named_once(result, _file_line(cell, "is unreadable"), _FILE_REMEDY)
    _assert_scripts_kept(cell, scripts)
    # The unreadable record is evidence, not garbage: APM leaves its bytes alone.
    assert cell.sidecar.read_text(encoding="utf-8") == "{not json"
    _assert_rerun_settled(cell, before, _file_line(cell, "is unreadable"), named=1)


# -- R137(a): an edited entry on the install/update MERGE path, record readable ----

_MERGE_REMEDY = "Remove the edited entry yourself if it is no longer wanted."


def _edited_entry(cell: _Scoped) -> str:
    """The edited entry's exact JSON, so a byte-identical keep is provable."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    container = _MERGE_HOOK_TARGETS[cell.target].event_container_key
    found = [
        json.dumps(entry, sort_keys=True)
        for entries in doc[container].values()
        for entry in entries
        if " strict" in json.dumps(entry)
    ]
    assert len(found) == 1, doc
    return found[0]


def _assert_merge_keep(cell: _Scoped, result, edited: str, fresh: str = "") -> None:
    """Exit 0; edited kept as is and the fresh entry once; one [!]; both records held.

    A kept record equal to the fresh one is tagged ``_apm_kept``: it names, never proves.
    """
    subject = f"Kept an edited hook entry in {cell.shown} that matches p's "
    tail = _assert_named_once(result, subject, _MERGE_REMEDY)
    _assert_command_shown(cell, tail)
    assert _edited_entry(cell) == edited
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 2 and rendered.count(" strict") == 1, rendered
    assert not fresh or rendered.count(fresh) == 1, rendered
    # R134: the edited entry's record stays beside the fresh entry's.
    record = cell.sidecar.read_text(encoding="utf-8")
    assert record.count("p.sh") == 2 and " strict" not in record, record
    # Same version: the kept record equals the fresh one, so it only names (#5681).
    assert record.count('"_apm_kept": true') == (0 if fresh else 1), record
    _assert_no_dangling(cell)


_MERGE_CELLS = [
    *((target, "project") for target in sorted(_MERGE_HOOK_TARGETS)),
    ("claude", "user"),
]


@pytest.mark.parametrize(("target", "scope"), _MERGE_CELLS)
def test_reinstall_keeps_an_edited_entry_and_writes_the_deployed_one(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """R137(a) same-version re-merge: the edit stays, the deployed entry is added once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    edited = _edited_entry(cell)

    result = cell.apm("install")

    _assert_merge_keep(cell, result, edited)
    settled = cell.config.read_bytes()
    again = cell.apm("install")  # I2: no third entry; still claimed, so named again
    _assert_named_once(
        again, f"Kept an edited hook entry in {cell.shown} that matches p's ", _MERGE_REMEDY
    )
    assert cell.config.read_bytes() == settled


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_update_keeps_an_edited_entry_and_writes_the_new_one(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R137(a) update (the commit moves): the edit stays, the new entry is added once."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, _name: _hook_package(root))
    repository = world.repos["p"]
    cell = _Scoped(world, target, False, repository.worktree, spec)
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest([spec])
    cell.apm("install")
    cell.edit_entry()
    edited = _edited_entry(cell)
    lock = world.project / "apm.lock.yaml"
    before = lock.read_text(encoding="utf-8")
    hooks = {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "bash ./scripts/p.sh --v2"}],
            }
        ]
    }
    write(repository.worktree / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    head = world.factory.commit(repository, message="v2").sha

    result = cell.apm("update", "--yes")

    after = lock.read_text(encoding="utf-8")
    assert head in after and head not in before, after  # the update moved the commit
    _assert_merge_keep(cell, result, edited, "--v2")
    assert "--v2" in cell.sidecar.read_text(encoding="utf-8")
    settled = cell.config.read_bytes()
    # I2: a rerun is a fixed point: no third entry, no byte changes. An up-to-date
    # cached install may skip the merge, so the naming-again half of R134 is
    # pinned by the reinstall cell above, which always re-merges.
    again = cell.apm("install")
    assert again.returncode == 0, _text(again)
    assert cell.config.read_bytes() == settled
    assert _edited_entry(cell) == edited


def test_a_retire_before_a_sibling_merge_states_the_end_state(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R151: whichever runs first, the one R133 line states the record as the command leaves it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    # "a" sorts before "k", so a's retire runs before k's merge rewrites the record.
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "a", "./vendor/a")
    _hook_package(cell.package, "a")
    _hook_package(world.project / "vendor" / "k", "k")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/a", "./vendor/k"])
    cell.apm("install")
    cell.sidecar.unlink()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(f"Kept the hook entries in {cell.shown}: ") == 1, text
    _assert_named_once(result, _file_line(cell, "has no record of it"), _FILE_REMEDY)
    assert "apm-hooks.json is missing" not in text, text
    assert "k.sh" in cell.sidecar.read_text(encoding="utf-8")  # the end state


def _two_script_cell(tmp_path: Path, apm_binary_path: Path, target: str, name: str = "p"):
    """*name* ships two Bash hooks (a.sh before, b.sh after the tool); returns cell and claims.

    Separate events keep each script in its own entry on every merged target
    (Cursor accepts no Write matcher; Antigravity nests handlers per event).
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, target, False, world.project / "vendor" / name, f"./vendor/{name}")
    _hook_package(cell.package, name)
    events = {
        event: [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": f"bash ./scripts/{s}.sh"}]}
        ]
        for event, s in (("PreToolUse", "a"), ("PostToolUse", "b"))
    }
    hooks = cell.package / ".apm" / "hooks"
    write(hooks / f"{name}.json", json.dumps({"hooks": events}))
    for script in ("a", "b"):
        write(hooks / "scripts" / f"{script}.sh", "#!/bin/bash\nexit 0\n")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest([cell.spec])
    cell.apm("install")
    claimed = {Path(path).name: path for path in _claimed_files(cell)}
    assert {"a.sh", "b.sh"} <= set(claimed), claimed
    return cell, claimed


def _edit_command(cell: _Scoped, change) -> None:
    """Rewrite the one deployed command that runs a.sh, as a user would."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    edited = 0

    def walk(node) -> None:
        nonlocal edited
        if isinstance(node, dict):
            if isinstance(node.get("command"), str) and "a.sh" in node["command"]:
                node["command"] = change(node["command"])
                edited += 1
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc)
    assert edited == 1, doc
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _claims(cell: _Scoped) -> set[str]:
    return {Path(path).name for path in _claimed_files(cell)}


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_drop_keeps_only_the_script_a_kept_entry_runs(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R94d: the edited entry's a.sh stays deployed and claimed; the retired entry's b.sh goes."""
    cell, claimed = _two_script_cell(tmp_path, apm_binary_path, target)
    _edit_command(cell, lambda command: command.replace("a.sh", "a.sh --user-flag"))

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert "a.sh --user-flag" in cell.config.read_text(encoding="utf-8")
    after = {Path(path).name for path in _claimed_files(cell)}
    assert "a.sh" in after and (cell.base / claimed["a.sh"]).is_file()
    assert "b.sh" not in cell.config.read_text(encoding="utf-8")
    # One end state on every merged target (antigravity's scripts were recorded
    # unattributed and silently kept until .agents/hooks/ mapped to its target).
    for retired in ("b.sh", "p.sh"):
        assert retired not in after and not (cell.base / claimed[retired]).exists(), after
        assert f"Kept {claimed[retired]}:" not in _text(result), _text(result)


def _as_v0392_lock(cell: _Scoped) -> int:
    """Rewrite antigravity's hook-script rows to the "legacy" target v0.39.2 wrote (#5570)."""
    path = cell.base / "apm.lock.yaml"
    lock = load_yaml(path)
    rows = [r for r in lock.get("deployments") or [] if r["value"].startswith(".agents/hooks/")]
    for row in rows:
        row["target"] = "legacy"
    dump_yaml(lock, path)
    return len(rows)


def test_a_v0392_lock_retires_antigravitys_dropped_hook_scripts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R187 upgrade path (red at b5d9036d): a v0.39.2 lock recorded p's antigravity scripts
    under "legacy". The next drop re-attributes p's own rows: b.sh and p.sh go, unclaimed;
    a.sh, which the user's edited entry runs, stays claimed, and that entry is named once."""
    cell, claimed = _two_script_cell(tmp_path, apm_binary_path, "antigravity")
    assert _as_v0392_lock(cell) == 3
    _edit_command(cell, lambda command: command.replace("a.sh", "a.sh --user-flag"))

    _drop_hooks(cell.package)
    result = cell.apm("install")

    _assert_named_once(result, f"Kept a hook entry in {cell.shown} that matches p's former ")
    after = _claims(cell)
    assert "a.sh" in after and (cell.base / claimed["a.sh"]).is_file(), after
    for retired in ("b.sh", "p.sh"):
        assert retired not in after and not (cell.base / claimed[retired]).exists(), after
    rows = load_yaml(cell.base / "apm.lock.yaml").get("deployments") or []
    hook_rows = [r for r in rows if r["value"].startswith(".agents/hooks/")]
    assert {r["target"] for r in hook_rows} == {"antigravity"}, hook_rows


def test_orphan_keeps_exactly_the_scripts_a_kept_entry_runs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R94d orphan path (red at 37ef48bb): removing p from apm.yml keeps a.sh, which the
    user's edited entry still runs, deployed and claimed; b.sh goes with its entry."""
    cell, claimed = _two_script_cell(tmp_path, apm_binary_path, "claude")
    _edit_command(cell, lambda command: command + " --user-flag")

    cell.manifest([])
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert "--user-flag" in cell.config.read_text(encoding="utf-8")
    assert "b.sh" not in cell.config.read_text(encoding="utf-8")
    assert (cell.base / claimed["a.sh"]).is_file() and "a.sh" in _claims(cell)
    assert not (cell.base / claimed["b.sh"]).exists() and "b.sh" not in _claims(cell)
    _assert_no_dangling_script(cell, claimed["a.sh"])


def test_orphan_dry_run_previews_the_scripts_the_real_run_keeps(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R94d preview parity (#5660 review): --dry-run never lists a.sh, which the user's
    edited entry still runs and the real run keeps; it lists b.sh, which the real run removes."""
    cell, claimed = _two_script_cell(tmp_path, apm_binary_path, "claude")
    _edit_command(cell, lambda command: command + " --user-flag")
    cell.manifest([])

    preview = _text(cell.apm("install", "--dry-run"))
    result = cell.apm("install")

    assert f"- {claimed['a.sh']}" not in preview, preview
    assert f"- {claimed['b.sh']}" in preview, preview
    assert result.returncode == 0, _text(result)
    assert (cell.base / claimed["a.sh"]).is_file() and "a.sh" in _claims(cell)
    assert not (cell.base / claimed["b.sh"]).exists()


@pytest.mark.parametrize(
    "lookalike",
    [
        pytest.param(lambda path: f"bash ../{path}", id="parent-dir"),
        pytest.param(lambda path: f"bash {path}.bak", id="bak-suffix"),
    ],
)
def test_a_lookalike_script_path_keeps_nothing(
    tmp_path: Path, apm_binary_path: Path, lookalike
) -> None:
    """R94d: an edited entry running ../<script> or <script>.bak does not run p's a.sh,
    so a.sh is retired and unclaimed on drop (an anchored whole-path match only)."""
    cell, claimed = _two_script_cell(tmp_path, apm_binary_path, "claude")
    _edit_command(cell, lambda _command: lookalike(claimed["a.sh"]))

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert not (cell.base / claimed["a.sh"]).exists() and "a.sh" not in _claims(cell)
    assert not (cell.base / claimed["b.sh"]).exists() and "b.sh" not in _claims(cell)


def test_a_siblings_merge_keeps_an_edited_entrys_record(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R134 (red at 37ef48bb): q's merge rebuilds apm-hooks.json after p's; p's edited entry
    keeps its record, so the next install names it again."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    _hook_package(world.project / "vendor" / "q", "q")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/q"])
    cell.apm("install")
    cell.edit_entry()
    subject = f"Kept an edited hook entry in {cell.shown} that matches p's "

    _assert_named_once(cell.apm("install"), subject, _MERGE_REMEDY)
    record = cell.sidecar.read_text(encoding="utf-8")
    assert record.count("p.sh") == 2 and "q.sh" in record, record

    _assert_named_once(cell.apm("install"), subject, _MERGE_REMEDY)


def test_an_emptied_hook_file_keeps_the_edited_entrys_record(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R134 + I1 (red at 37ef48bb): p ships an empty hook file; its edited entry stays named
    and its record keeps apm-hooks.json. Restored to the deployed bytes, the entry and
    its record both retire on the next install."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    original = cell.config.read_bytes()
    cell.edit_entry()
    write(cell.package / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {}}))

    result = cell.apm("install")

    _assert_named_once(result, f"Kept an edited hook entry in {cell.shown} that matches p's ")
    assert cell.sidecar.is_file() and "p.sh" in cell.sidecar.read_text(encoding="utf-8")

    cell.config.write_bytes(original)  # the user restores the deployed entry
    again = cell.apm("install")

    assert again.returncode == 0, _text(again)
    assert "p.sh" not in cell.config.read_text(encoding="utf-8")
    assert "p.sh" not in _sidecar_text(cell)


def _commands(config: Path) -> list[str]:
    """Every hook command string in *config*, parsed (JSON text escapes the quotes)."""

    def walk(node) -> list[str]:
        if isinstance(node, dict):
            own = [node["command"]] if isinstance(node.get("command"), str) else []
            return own + [found for value in node.values() for found in walk(value)]
        return [found for value in node for found in walk(value)] if isinstance(node, list) else []

    return walk(json.loads(config.read_text(encoding="utf-8")))


def _edited_p(config: Path) -> list[str]:
    return [command for command in _commands(config) if command.endswith('p.sh" strict')]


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


def test_a_users_entry_running_nothing_of_k_in_its_former_slot_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL 11:24 shared evidence rule (R126 rebind of R179/S2): an unmarked entry in k's
    slot that runs no script k deployed is the user's. Beside p's retained edited entry,
    uninstalling k keeps it byte-identical, names it once as the user's, and exits 0.
    Its sibling, an entry that runs k's script, still refuses:
    test_a_shared_interpreter_word_never_narrows_an_unrecorded_owner."""
    cell = _retained_world(tmp_path, apm_binary_path, "same")
    cell.apm("install")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./tools/mine.sh"}]}
    doc["hooks"]["PreToolUse"].append(mine)
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    result = cell.world.apm("uninstall", "./vendor/k", expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert "Cannot remove" not in text, text
    assert text.count("APM has no record of writing this entry") == 1, text
    assert "mine.sh" in text, text
    after = json.loads(cell.config.read_text(encoding="utf-8"))
    assert after["hooks"]["PreToolUse"].count(mine) == 1, after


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
                handler["command"] += " strict"
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    _drop_records(cell.config.parent / "apm-hooks.json", "k.sh")
    scripts = sorted(cell.config.parent.rglob("k.sh"))
    assert scripts, "k's script was not deployed"
    before = cell.config.read_bytes()

    result = cell.world.apm("uninstall", "./vendor/k", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Cannot remove") == 1, text
    assert "runs k's former script" in text and "p's" not in text and "p.sh" not in text, text
    assert cell.config.read_bytes() == before
    assert all(path.is_file() for path in scripts), "a script a kept entry runs was deleted"


def test_a_siblings_orphan_retirement_keeps_the_tagged_record(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R192 (red at 100f5003): p holds its fresh entry and an edited one whose record equals
    the fresh record (tagged _apm_kept). Another owner o's orphan retirement rebuilds
    apm-hooks.json; both p records survive, one tagged. p's uninstall then names the edited
    entry once and changes nothing (R163: the tagged record never proves the edit)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    cell = _Scoped(world, "claude", False, world.project / "vendor" / "p", "./vendor/p")
    _hook_package(cell.package)
    _hook_package(world.project / "vendor" / "o", "o")
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.manifest(["./vendor/p", "./vendor/o"])
    cell.apm("install")
    cell.edit_entry()
    cell.apm("install")  # same version: the fresh entry beside the edit, its record tagged
    record = cell.sidecar.read_text(encoding="utf-8")
    assert record.count("p.sh") == 2 and record.count('"_apm_kept": true') == 1, record

    cell.manifest(["./vendor/p"])
    orphaned = cell.apm("install")

    assert orphaned.returncode == 0, _text(orphaned)
    record = cell.sidecar.read_text(encoding="utf-8")
    assert "o.sh" not in record, record
    assert record.count("p.sh") == 2 and record.count('"_apm_kept": true') == 1, record
    before = cell.config.read_bytes()

    result = cell.world.apm("uninstall", "./vendor/p", expect=None)

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("Cannot remove") == 1 and text.count(" strict") == 1, text
    assert cell.config.read_bytes() == before


def _r171b_cells() -> list:
    """Every merged hook target at project scope, and at -g where hooks deploy there."""
    cells = []
    for scope, targets in (("project", sorted(_MERGE_HOOK_TARGETS)), ("user", _USER_TARGETS)):
        for target in targets:
            cells.append(pytest.param(target, scope, "malformed", id=f"{scope}-{target}-malformed"))
            cells.append(
                pytest.param(
                    target,
                    scope,
                    "eacces",
                    id=f"{scope}-{target}-eacces",
                    marks=pytest.mark.skipif(
                        sys.platform == "win32", reason="POSIX permission bits"
                    ),
                )
            )
    return cells


def _holds_only_apm_content(target: str, document: bytes) -> bool:
    """Whether a config holds nothing but APM's hook container and its defaults."""
    config = _MERGE_HOOK_TARGETS[target]
    keys = set(json.loads(document)) - {config.event_container_key}
    return keys <= set(config.top_level_defaults)


@pytest.mark.parametrize(("target", "scope", "broken"), _r171b_cells())
def test_drop_with_an_unreadable_config_keeps_entries_and_scripts(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, broken: str
) -> None:
    """R171b (#5663 class): p drops its hooks while the config cannot be read (EACCES or
    malformed). The entries stay, so their scripts stay deployed and claimed, the config is
    named once with a next step and the exit is 0; once repaired, both retire together."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    scripts = _claimed_scripts(cell)
    original = cell.config.read_bytes()
    if broken == "eacces":
        cell.config.chmod(0)
    else:
        cell.config.write_text("{not json", encoding="utf-8")
    broken_bytes = None if broken == "eacces" else cell.config.read_bytes()

    _drop_hooks(cell.package)
    try:
        result = cell.apm("install")
    finally:
        cell.config.chmod(0o644)

    assert result.returncode == 0, _text(result)
    subject = f"Kept hook entries of p in {cell.shown}: the file could not be read or rewritten"
    if broken == "eacces":
        _assert_named_once(
            result, subject, "the next install retires the entries and their scripts."
        )
    else:
        # R189d: the parse refusal names the malformed config once, instead of R171b's line.
        text = _text(result)
        assert text.count("Refusing to change ") == 1, text
        start = text.index("Refusing to change ")
        refusal = text[start:].split("[", 1)[0]
        assert "[!]" in text[max(0, start - 40) : start], text
        assert cell.config.name in refusal and ": it is not valid JSON (" in refusal, text
        assert "APM left the file unchanged." in refusal, text
        assert "Kept hook entries of p" not in text, text
    if broken_bytes is not None:
        assert cell.config.read_bytes() == broken_bytes
    assert _claimed_scripts(cell) == scripts
    assert all((cell.base / path).is_file() for path in scripts), scripts

    cell.config.write_bytes(original)  # the user repairs the config
    repaired = cell.apm("install")

    assert repaired.returncode == 0, _text(repaired)
    if _holds_only_apm_content(target, original):
        assert not cell.config.exists()  # APM's emptied config goes, as shipped
    else:
        assert "p.sh" not in cell.config.read_text(encoding="utf-8")
    assert _claimed_scripts(cell) == []
    assert not any((cell.base / path).exists() for path in scripts), scripts
    # I2: a rerun after the repair changes no byte and names nothing.
    settled = cell.config.read_bytes() if cell.config.exists() else None
    lock = cell.base / "apm.lock.yaml" if not cell.user else None
    lock_before = lock.read_bytes() if lock is not None and lock.exists() else None
    again = cell.apm("install")
    assert again.returncode == 0, _text(again)
    assert (cell.config.read_bytes() if cell.config.exists() else None) == settled
    if lock_before is not None:
        assert lock.read_bytes() == lock_before
    assert "Kept " not in _text(again), _text(again)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_former_version_twin_keeps_its_script_through_uninstall(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """R189c union (#5602 x #5684): the user's copy of p's v1 entry, after p v1.1 is
    reinstalled, never refuses uninstall; one owner names it once and holds its script."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", scope)
    twin = _add_twin(cell)
    hook_file = cell.package / ".apm" / "hooks" / "p.json"
    hook_file.write_text(
        hook_file.read_text(encoding="utf-8").replace("p.sh", "p.sh v1.1"), encoding="utf-8"
    )
    cell.apm("install")
    (script,) = (cell.config.parent / "hooks").rglob("p.sh")
    script_bytes = script.read_bytes()

    result = cell.world.apm(
        *(("uninstall", "-g", cell.spec) if cell.user else ("uninstall", cell.spec)),
        cwd=cell.world.isolated.home if cell.user else None,
        expect=None,
    )

    text = _text(result)
    assert result.returncode == 0, text
    assert "Cannot remove" not in text, text
    owner, rule_f = (
        text.count("that runs a script of the removed package"),
        text.count("p's former"),
    )
    assert (owner, rule_f) == (1, 0), text  # ONE owner names the twin: both texts total 1
    assert json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [twin]
    assert script.read_bytes() == script_bytes, "the script the twin runs was removed"


@pytest.mark.parametrize("variant", ["own", "edited-copy"])
def test_a_users_own_entry_in_a_deleted_entrys_slot_never_blocks_uninstall(
    tmp_path: Path, apm_binary_path: Path, variant: str
) -> None:
    """S27 (QL, one provenance owner for audit and uninstall): the user deletes p's entry
    and adds their own in the same event and matcher. It runs none of p's paths, so audit
    never calls it APM's and uninstall keeps it, named once, exit 0. An entry that still
    runs p's script is an edited copy: audit owns it and uninstall refuses, as before."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    rows = doc["hooks"]["PreToolUse"]
    deployed = next(h["command"] for r in rows for h in r["hooks"] if "p.sh" in h["command"])
    command = "echo mine" if variant == "own" else f"{deployed} --mine"
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    doc["hooks"]["PreToolUse"] = [r for r in rows if "p.sh" not in json.dumps(r)] + [mine]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    audit = cell.world.apm("audit", "--no-policy", expect=None)
    inventory = audit.stdout + audit.stderr
    owned = "Discovered/apm-owned-entry: .claude/settings.json at /hooks/PreToolUse/0/hooks/0"
    untracked = "Discovered/untracked: .claude/settings.json at /hooks/PreToolUse/0/hooks/0"
    assert (owned if variant == "edited-copy" else untracked) in inventory, inventory
    assert (untracked if variant == "edited-copy" else owned) not in inventory, inventory

    result = cell.world.apm("uninstall", cell.spec, expect=None)

    text = _text(result)
    after = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert after == [mine], text  # the user's entry is never rewritten or removed
    if variant == "own":
        assert result.returncode == 0, text
        assert text.count("in _local/p's former PreToolUse/Bash slot") == 1, text
        assert not (cell.base / ".claude" / "hooks" / "p" / "scripts" / "p.sh").exists()
    else:
        assert result.returncode == 1, text
        assert text.count("APM cannot prove it wrote it") == 1, text
        assert (cell.base / ".claude" / "hooks" / "p" / "scripts" / "p.sh").is_file()


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_reinstall_never_calls_a_users_own_entry_in_apms_slot_edited(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S27 (QL, one provenance owner): the user deletes p's entry and adds their own in the
    same slot. It runs nothing p deployed, so reinstall never calls it an edited APM entry,
    never claims it in apm-hooks.json, and leaves it byte-identical."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    hooks = doc["hooks"]
    (event,) = [e for e, rows in hooks.items() if "p.sh" in json.dumps(rows)]
    rows = hooks[event]
    (apm,) = [r for r in rows if "p.sh" in json.dumps(r)]
    mine = json.loads(json.dumps(apm).replace("p.sh", "mine.sh").replace("hooks/p/", "tools/"))
    hooks[event] = [r for r in rows if r is not apm] + [mine]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert "edited" not in text, text
    after = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"][event]
    assert mine in after, after  # byte-identical (JSON-equal) and kept
    assert "_apm_kept" not in cell.sidecar.read_text(encoding="utf-8")
