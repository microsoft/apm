"""Hook entries APM cannot prove it wrote are kept AND named (#5559).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
when a package stops shipping a hook (install) or is removed (uninstall) and
APM cannot prove a remaining merged entry is its own, because the user edited
it or the apm-hooks.json record is missing, recreated without it or
unreadable, APM keeps the entry and prints one warning naming the config file,
the package and the entry's current command; every other byte is unchanged
(source: #5559 apm-scope:v1 records, amended for uninstall).
CELL: OP={install(drop-hook),uninstall(R94b refusal, #5593)} PRIM=hook(merged) SCOPE={project,user}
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
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.lifecycle.known import KnownFailure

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
_MANAGED = "APM no longer manages it"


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


def _assert_named_once(result, subject: str) -> None:
    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(subject) == 1, text
    tail = text[text.index(subject) :]
    assert "p.sh" in tail.split(")", 1)[0], text
    assert _MANAGED in tail, text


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
    _assert_named_once(result, f"Kept a hook entry in {cell.shown} that matches p's former ")
    assert "--strict)" in _text(result), _text(result)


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
    _assert_named_once(result, f"Kept a hook entry in {cell.shown} that runs p's former script")
    assert f"{cell.root_dir}/apm-hooks.json is missing, so {_MANAGED}" in _text(result)


# R94b: uninstall of an entry APM cannot prove is a preflight refusal; the
# transactional uninstall preflight lands with #5602 (tracking #5593).
_UNINSTALL_REFUSES = KnownFailure(
    "#5593",
    "uninstall removes a package whose hook entry it cannot prove instead of refusing",
    r"uninstall did not refuse",
)


def _uninstall_state(cell: _Scoped) -> tuple:
    config_root = cell.world.isolated.config_root if cell.user else cell.world.project
    files = (cell.config, cell.sidecar, config_root / "apm.yml", config_root / "apm.lock.yaml")
    return tuple(path.read_bytes() if path.exists() else None for path in files)


def _assert_uninstall_refused(cell: _Scoped, notice: str) -> None:
    before = _uninstall_state(cell)

    result = cell.apm("uninstall", cell.spec)

    text = _text(result)
    assert result.returncode == 1, "uninstall did not refuse an unproven entry: " + text
    assert text.count(notice) == 1 and "(command: " in text, text
    assert _uninstall_state(cell) == before
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    doc[_MERGE_HOOK_TARGETS[cell.target].event_container_key] = {}
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    assert cell.apm("uninstall", cell.spec).returncode == 0


@pytest.mark.parametrize(
    ("target", "scope"), [pytest.param(*cell, marks=_UNINSTALL_REFUSES.mark()) for cell in _CELLS]
)
def test_uninstall_refuses_an_edited_entry(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S2 on uninstall: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    _assert_uninstall_refused(cell, f"Kept a hook entry in {cell.shown} that matches ")


@pytest.mark.parametrize(
    ("target", "scope"), [pytest.param(*cell, marks=_UNINSTALL_REFUSES.mark()) for cell in _CELLS]
)
def test_uninstall_refuses_an_entry_whose_ownership_record_is_deleted(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """S4 on uninstall: refused before any change, named; rerun after the fix completes."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.sidecar.unlink()
    _assert_uninstall_refused(cell, f"Kept a hook entry in {cell.shown} that runs p's former")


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


def test_a_users_twin_survives_uninstall(tmp_path: Path, apm_binary_path: Path) -> None:
    """F on uninstall: the user's identical twin is never removed."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    twin = _add_twin(cell)

    result = cell.world.apm("uninstall", cell.spec, expect=None)

    # Whether uninstall retires the proven copy or refuses first (R94b, #5602),
    # the user's twin is never removed.
    remaining = json.loads(cell.config.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert twin in remaining, _text(result)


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

    _assert_named_once(
        result, "Kept a hook entry in .claude/settings.json that runs p's former script"
    )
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
    _assert_named_once(
        result, "Kept a hook entry in .claude/settings.json that runs p's former script"
    )
    assert ".claude/apm-hooks.json has no record of it" in _text(result), _text(result)


def test_a_corrupt_sidecar_names_the_entry(tmp_path: Path, apm_binary_path: Path) -> None:
    """An unreadable apm-hooks.json proves nothing: the entry stays and is named."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    cell.sidecar.write_text("{not json", encoding="utf-8")
    before = cell.config.read_bytes()

    _drop_hooks(cell.package)
    result = cell.apm("install")

    assert cell.config.read_bytes() == before
    _assert_named_once(
        result, "Kept a hook entry in .claude/settings.json that runs p's former script"
    )
    assert ".claude/apm-hooks.json is unreadable" in _text(result)
