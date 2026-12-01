"""A shared merged hook entry retires with its last owner (OWNER-MULTIPLICITY axis).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
an identical hook entry two packages ship is merged into one target config; it is
still owned while either package is installed, so uninstalling one keeps it
silently, and uninstalling the last retires it. No uninstall prints a "Kept" line,
every one exits 0, and the config file APM created is gone at the end.
CELL: OP=uninstall PRIM=hook(merged) OWNERS={1,2} TGT=_MERGE_HOOK_TARGETS
SCOPE={project,user} ORDER={ab,ba}; axis and ids in tests/lifecycle/owner_multiplicity.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.lifecycle.owner_multiplicity import OBLIGATION, cell_id, cells

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
    ),
]

_COMMAND = "echo shared-owner-hook"
_CELLS = cells()


def _package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]}]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    # A non-hook primitive too, so every target records a lock row (#5570).
    write(root / ".apm" / "instructions" / f"{name}.instructions.md", "---\n---\nKeep.\n")


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, cell: dict[str, str]) -> None:
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.user = cell["SCOPE"] == "user"
        profile = KNOWN_TARGETS[cell["TGT"]]
        root_dir = (profile.user_root_dir or profile.root_dir) if self.user else profile.root_dir
        base = self.world.isolated.home if self.user else self.world.project
        self.shown = f"{root_dir}/{_MERGE_HOOK_TARGETS[cell['TGT']].config_filename}"
        self.config = base / self.shown
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.target = cell["TGT"]
        names = ("a", "b")[: int(cell["OWNERS"])]
        packages = self.world.isolated.package_root if self.user else self.world.project / "vendor"
        self.specs = {}
        for name in names:
            _package(packages / name, name)
            self.specs[name] = str(packages / name) if self.user else f"./vendor/{name}"
        self.manifest(list(self.specs.values()))

    def manifest(self, deps: list[str]) -> None:
        root = self.world.isolated.config_root if self.user else self.world.project
        dump_yaml(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": [self.target],
                "dependencies": {"apm": deps},
                "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
            },
            root / "apm.yml",
        )

    def apm(self, *args: str):
        if self.user:
            return self.world.apm(
                args[0], "-g", *args[1:], cwd=self.world.isolated.home, expect=None
            )
        return self.world.apm(*args, expect=None)

    @property
    def lock_text(self) -> str:
        root = self.world.isolated.config_root if self.user else self.world.project
        lock = root / "apm.lock.yaml"
        return lock.read_text(encoding="utf-8") if lock.is_file() else ""

    def records(self) -> int:
        """Ownership records of the shared entry in ``apm-hooks.json``."""
        sidecar = self.config.parent / "apm-hooks.json"
        if not sidecar.is_file():
            return 0
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        return sum(
            _COMMAND in json.dumps(record)
            for records in data.values()
            if isinstance(records, list)
            for record in records
        )

    def entries(self) -> int:
        if not self.config.is_file():
            return 0
        return self.config.read_text(encoding="utf-8").count(_COMMAND)


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("cell", _CELLS, ids=[cell_id(cell) for cell in _CELLS])
def test_a_shared_hook_entry_retires_with_its_last_owner(
    tmp_path: Path, apm_binary_path: Path, cell: dict[str, str]
) -> None:
    world = _World(tmp_path, apm_binary_path, cell)
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    owners = len(world.specs)
    # One copy and one record per owner (the merge keeps one entry per package and content).
    assert (world.entries(), world.records()) == (owners, owners), world.shown
    assert all(spec in world.lock_text for spec in world.specs.values()), world.lock_text

    order = list(world.specs) if cell["ORDER"] == "ab" else list(reversed(world.specs))
    for index, name in enumerate(order):
        result = world.apm("uninstall", world.specs[name])
        text = _text(result)
        left = owners - index - 1
        assert result.returncode == 0, f"{OBLIGATION}: {text}"
        assert "Kept" not in text and "[x]" not in text, f"{OBLIGATION}: {text}"
        assert "has no record of it" not in text, f"{OBLIGATION}: {text}"
        assert (world.entries(), world.records()) == (left, left), f"{OBLIGATION}: {text}"
        assert world.specs[name] not in world.lock_text, f"{OBLIGATION}: {name}'s lock row stayed"
    assert not world.config.exists(), f"{OBLIGATION}: {world.shown} left behind"


def _root_hooks(world: _World) -> Path:
    """The project's own .apm hook, identical to the dependencies' entry."""
    path = world.world.project / ".apm" / "hooks" / "root.json"
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": _COMMAND}]}]
    }
    write(path, json.dumps({"hooks": hooks}))
    return path


@pytest.mark.parametrize("order", ["dependency-first", "root-first"])
@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_a_root_local_hook_and_an_identical_dependency_hook_each_retire_with_their_owner(
    tmp_path: Path, apm_binary_path: Path, target: str, order: str
) -> None:
    """The project's own hook and a dependency's identical one are two owners: each
    copy retires exactly when its owner leaves, and nothing is named."""
    world = _World(tmp_path, apm_binary_path, {"OWNERS": "1", "TGT": target, "SCOPE": "project"})
    root_hooks = _root_hooks(world)
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    assert (world.entries(), world.records()) == (2, 2), world.shown

    def leave(owner: str):
        if owner == "dependency":
            # Uninstall re-deploys no root-local content; the next install does.
            removed = world.apm("uninstall", world.specs["a"])
            return removed if removed.returncode else world.apm("install")
        root_hooks.unlink()
        return world.apm("install")

    steps = ["dependency", "root"] if order == "dependency-first" else ["root", "dependency"]
    for index, owner in enumerate(steps):
        result = leave(owner)
        text = _text(result)
        left = 1 - index
        assert result.returncode == 0, f"{OBLIGATION}: {text}"
        assert "Kept" not in text and "[x]" not in text, f"{OBLIGATION}: {text}"
        assert (world.entries(), world.records()) == (left, left), f"{OBLIGATION}: {text}"
    assert not world.config.exists(), f"{OBLIGATION}: {world.shown} left behind"


def _add_record(world: _World, marker: str) -> None:
    """Add a record of the shared entry under *marker* (a legacy spelling of an owner)."""
    sidecar = world.config.parent / "apm-hooks.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    for records in data.values():
        if isinstance(records, list):
            records += [
                {**record, "_apm_source": marker}
                for record in list(records)
                if _COMMAND in json.dumps(record)
            ]
    sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _add_twin(world: _World) -> None:
    """The user adds an entry byte-identical to the deployed one."""
    doc = json.loads(world.config.read_text(encoding="utf-8"))
    container = doc[_MERGE_HOOK_TARGETS[world.target].event_container_key]
    for entries in container.values():
        for entry in list(entries):
            if _COMMAND in json.dumps(entry):
                entries.append(json.loads(json.dumps(entry)))
                break
    world.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_one_package_recorded_under_two_spellings_proves_one_entry(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A package recorded under its canonical marker and its legacy leaf name is ONE
    owner: uninstall removes its one entry and the user's identical twin stays."""
    world = _World(tmp_path, apm_binary_path, {"OWNERS": "1", "TGT": target, "SCOPE": "project"})
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    assert world.entries() == 1, world.shown
    _add_record(world, "a")  # the legacy leaf spelling of ./vendor/a
    _add_twin(world)
    assert world.entries() == 2

    result = world.apm("uninstall", world.specs["a"])

    text = _text(result)
    assert result.returncode == 0, text
    assert world.entries() == 1, f"the user's identical twin was removed: {text}"


_AFTER_DROP = {
    "install": lambda world: world.apm("install"),
    "uninstall": lambda world: world.apm("uninstall", world.specs["a"]),
    "prune": lambda world: (world.manifest([]), world.apm("prune"))[1],
}


@pytest.mark.parametrize("op", sorted(_AFTER_DROP))
@pytest.mark.parametrize("spellings", ["canonical-then-leaf", "leaf-then-canonical"])
def test_a_package_that_drops_its_hooks_never_keeps_a_record_for_the_user_twin(
    tmp_path: Path, apm_binary_path: Path, spellings: str, op: str
) -> None:
    """A package recorded under its canonical and legacy leaf marker drops its hooks:
    its entry is retired, the user's identical twin is not given the second record,
    and the next install, uninstall or prune keeps the twin."""
    world = _World(tmp_path, apm_binary_path, {"OWNERS": "1", "TGT": "claude", "SCOPE": "project"})
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    _add_record(world, "a")
    if spellings == "leaf-then-canonical":
        sidecar = world.config.parent / "apm-hooks.json"
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        data = {event: list(reversed(records)) for event, records in data.items()}
        sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _add_twin(world)
    package = world.world.project / "vendor" / "a"
    for path in (package / ".apm" / "hooks").iterdir():
        path.unlink()
    (package / ".apm" / "hooks").rmdir()

    dropped = world.apm("install")

    assert dropped.returncode == 0, _text(dropped)
    assert world.entries() == 1, _text(dropped)
    after = _AFTER_DROP[op](world)
    assert after.returncode == 0, _text(after)
    assert world.entries() == 1, f"the user's identical twin was removed: {_text(after)}"
