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
import shutil
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import _hook_package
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


def test_a_copy_two_packages_sharing_a_leaf_name_leave_behind_is_named_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Rule: a copy is retired by the record that proves it. A legacy leaf record two
    installed packages could both own proves at most one copy, so when the other
    package's canonical record already proves one, uninstalling both retires that one;
    the copy left runs their former script and is named once with how to remove it,
    the script stays, and the lock records neither (no silent leftover)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    repos = {}
    for org in ("org1", "org2"):
        repository = world.factory.create(f"{org}-x")
        _hook_package(repository.worktree, "x")  # both deploy .claude/hooks/x/scripts/x.sh
        world.factory.commit(repository, message=f"publish {org}/x")
        repos[org] = repository
    world.env = world.factory.url_rewrite_subprocess_env_many(
        [(repo, f"https://github.com/{org}/x.git") for org, repo in repos.items()]
    )
    deps = ["org1/x", "org2/x"]
    target = "claude"
    config = world.project / ".claude" / "settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": deps},
            "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
        },
        world.project / "apm.yml",
    )
    installed = world.apm("install", expect=None)
    assert installed.returncode == 0, _text(installed)
    assert config.read_text(encoding="utf-8").count("x.sh") == 2
    sidecar = config.parent / "apm-hooks.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    for records in data.values():
        for record in records:
            if record.get("_apm_source") == "org1/x":
                record["_apm_source"] = "x"  # the legacy leaf spelling
    sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    result = world.apm("uninstall", *deps, expect=None)

    text = _text(result)
    left = config.read_text(encoding="utf-8").count("x.sh") if config.is_file() else 0
    lock_path = world.project / "apm.lock.yaml"
    lock = lock_path.read_text(encoding="utf-8") if lock_path.is_file() else ""
    assert result.returncode == 0, text
    assert "org1/x" not in lock and "org2/x" not in lock, lock
    assert left == 1, text
    assert text.count("Kept a PreToolUse/Bash hook entry in .claude/settings.json") == 1, text
    assert "Remove them yourself if they are no longer wanted." in text, text
    assert (world.project / ".claude" / "hooks" / "x" / "scripts" / "x.sh").is_file()


def _scripted_world(tmp_path: Path, apm_binary_path: Path) -> _World:
    world = _World(tmp_path, apm_binary_path, {"OWNERS": "1", "TGT": "claude", "SCOPE": "project"})
    package = world.world.project / "vendor" / "a"
    shutil.rmtree(package / ".apm" / "hooks")
    _hook_package(package, "a")  # an entry that runs the package's deployed script
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    return world


def _script_entries(world: _World) -> list[str]:
    doc = json.loads(world.config.read_text(encoding="utf-8")) if world.config.is_file() else {}
    return [
        json.dumps(entry, sort_keys=True)
        for entries in (doc.get("hooks") or {}).values()
        for entry in entries
        if "a.sh" in json.dumps(entry)
    ]


def _respell(world: _World, spellings: str) -> None:
    """Record the deployed entry under the chosen marker spellings, in that order."""
    sidecar = world.config.parent / "apm-hooks.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    for event, records in data.items():
        if not isinstance(records, list):
            continue
        ours = [r for r in records if "a.sh" in json.dumps(r)]
        rest = [r for r in records if r not in ours]
        canonical = [dict(r) for r in ours]
        leaf = [{**r, "_apm_source": "a"} for r in ours]
        data[event] = (
            rest
            + {
                "canonical-then-leaf": canonical + leaf,
                "leaf-then-canonical": leaf + canonical,
                "canonical-only": canonical,
                "leaf-only": leaf,
            }[spellings]
        )
    sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "spellings", ["canonical-then-leaf", "leaf-then-canonical", "canonical-only", "leaf-only"]
)
def test_uninstall_after_a_package_dropped_its_hooks_keeps_the_user_twin_named(
    tmp_path: Path, apm_binary_path: Path, spellings: str
) -> None:
    """After a package drops its hooks, APM itself removed the record it no longer needs
    and the lock claims no hook of it: uninstall keeps the user's identical twin,
    names it once, and exits 0 with the package gone from the lock."""
    world = _scripted_world(tmp_path, apm_binary_path)
    _respell(world, spellings)
    _assert_drop_then_uninstall_keeps_the_twin(world)


def _assert_drop_then_uninstall_keeps_the_twin(
    world: _World, *, exec_status: str | None = None
) -> None:
    (entry,) = _script_entries(world)
    doc = json.loads(world.config.read_text(encoding="utf-8"))
    doc["hooks"]["PreToolUse"].append(json.loads(entry))
    world.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(world.world.project / "vendor" / "a" / ".apm" / "hooks")
    dropped = world.apm("install")
    assert dropped.returncode == 0, _text(dropped)
    assert _script_entries(world) == [entry], _text(dropped)
    if exec_status is not None:  # the row still deploys another executable kind
        assert f"exec_status: {exec_status}" in world.lock_text, world.lock_text

    result = world.apm("uninstall", world.specs["a"])

    text = _text(result)
    assert result.returncode == 0, text
    assert _script_entries(world) == [entry], text
    assert text.count("Kept ") == 1 and ".claude/settings.json" in text, text
    assert "Uninstall stopped" not in text, text
    assert (world.world.project / ".claude" / "hooks" / "a" / "scripts" / "a.sh").is_file()
    assert world.specs["a"] not in world.lock_text, world.lock_text


def test_a_package_that_dropped_its_hooks_but_keeps_an_mcp_server_leaves_the_twin_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package that still deploys an MCP server but no hooks claims no hook config:
    uninstall keeps the user's identical twin, names it once, holds its script, rc 0."""
    world = _scripted_world(tmp_path, apm_binary_path)
    manifest = world.world.project / "vendor" / "a" / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + "dependencies:\n  mcp:\n    - name: a-srv\n      registry: false\n"
        "      transport: stdio\n      command: a-mcp\n",
        encoding="utf-8",
    )
    root = world.world.project / "apm.yml"
    data = load_yaml(root)
    data["executables"] = {"allow": {world.specs["a"]: {"hooks": True, "mcp": True}}}
    dump_yaml(data, root)
    _assert_drop_then_uninstall_keeps_the_twin(world, exec_status="deployed")


def _remote_scripted_world(tmp_path: Path, apm_binary_path: Path) -> _World:
    world = _World(tmp_path, apm_binary_path, {"OWNERS": "1", "TGT": "claude", "SCOPE": "project"})
    spec = world.world.publish("a", _hook_package)
    world.specs = {"a": spec}
    world.manifest([spec])
    installed = world.apm("install")
    assert installed.returncode == 0, _text(installed)
    return world


@pytest.mark.parametrize("source", ["local", "remote"])
@pytest.mark.parametrize("approval", ["allowed", "ungated"])
def test_uninstall_refuses_when_the_lock_claims_hooks_and_the_record_is_gone(
    tmp_path: Path, apm_binary_path: Path, source: str, approval: str
) -> None:
    """R133 stays: the lock still claims the package's hooks and the record was deleted
    by hand, so which entry is APM's cannot be told: refused once, nothing changed."""
    build = _scripted_world if source == "local" else _remote_scripted_world
    world = build(tmp_path, apm_binary_path)
    if approval == "ungated":  # the lock row carries no executable status
        lock_path = world.world.project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        for row in lock.get("dependencies") or []:
            row.pop("exec_status", None)
        dump_yaml(lock, lock_path)
    (entry,) = _script_entries(world)
    doc = json.loads(world.config.read_text(encoding="utf-8"))
    doc["hooks"]["PreToolUse"].append(json.loads(entry))  # the user's identical twin
    world.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (world.config.parent / "apm-hooks.json").unlink()
    before = (world.config.read_bytes(), world.lock_text)

    result = world.apm("uninstall", world.specs["a"])

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count("apm-hooks.json is missing") == 1, text
    assert (world.config.read_bytes(), world.lock_text) == before


def test_a_package_whose_installed_copy_lost_its_hooks_leaves_its_entry_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Rule: with no executable status recorded, no hook files left in the installed copy
    and no ownership record, nothing proves which entry APM wrote: uninstall keeps the
    entry and the script it runs, names it once, and the lock records no row for it."""
    world = _scripted_world(tmp_path, apm_binary_path)
    lock_path = world.world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for row in lock.get("dependencies") or []:
        row.pop("exec_status", None)
    dump_yaml(lock, lock_path)
    (installed,) = (world.world.project / "apm_modules").rglob(".apm/hooks")
    shutil.rmtree(installed)
    (world.config.parent / "apm-hooks.json").unlink()
    script = world.world.project / ".claude" / "hooks" / "a" / "scripts" / "a.sh"
    before = (world.config.read_bytes(), script.read_bytes())

    result = world.apm("uninstall", world.specs["a"])

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count("Kept ") == 1, text
    assert (world.config.read_bytes(), script.read_bytes()) == before
    assert world.specs["a"] not in world.lock_text, world.lock_text
