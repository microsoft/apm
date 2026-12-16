"""``apm list`` in the lifecycle engine: the read-only op and its laws (#5745, #5916).

PROMISE: P-INV-I2/I5/I6/I7/I8/I9 for op ``list`` -- a read-only command keeps the
invariants that apply to it: repeated on an unchanged tree it prints the same
bytes and writes nothing (I2), it never writes (I5), prints ASCII (I6), refuses
with a named cause and no write when it cannot answer (I7), keeps its exit
contract (I8) and prints no duplicate lines (I9). I1, I3 and I4 are n/a
(tests/quality/promise_obligations.json).
PROMISE: P-LAW-list.reflects_lifecycle_state, P-LAW-list.target_is_filter,
P-LAW-list.one_row_per_copy (tests/fixtures/lifecycle_bug_ledger/property_catalog/).

Every command runs through the scenario kit, so ``check_cross_cutting`` earns
the op ``list`` receipts; the laws compare parsed list views (list_oracle).
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.commands.list_cmd import harness_folders
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import harness_contract, list_oracle
from tests.lifecycle.machines._list_observation import plant, recorded_paths
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.world import World
from tests.utils.apm_launcher import apm_command, startup_env

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I6",
        "P-INV-I7",
        "P-INV-I8",
        "P-INV-I9",
        "P-LAW-list.reflects_lifecycle_state",
        "P-LAW-list.target_is_filter",
        "P-LAW-list.one_row_per_copy",
    ),
]

_PACKAGE = "p-skill:git"


def _target() -> str:
    """The first registry target every list promise applies to at project scope."""
    return harness_contract.applicable("HC-LIST-01", harness_contract.PROJECT)[0][0]


@pytest.fixture
def scenario(lifecycle_world: World) -> Scenario:
    run = Scenario(lifecycle_world, [_PACKAGE], targets=(_target(),))
    run.run(f"install {_PACKAGE}")
    return run


def _listed(scenario: Scenario, line: str, *, exit: int = 0):
    return scenario.run(line, read_only=True, exit=exit).result


def test_list_keeps_the_read_only_invariants(scenario: Scenario) -> None:
    for line in ("list", "list -f json", "list -v", f"list -t {_target()}"):
        first = _listed(scenario, line)
        again = _listed(scenario, line)
        # I2: the oracle compared both runs on the same tree; the bytes agree here too.
        assert (again.stdout, again.stderr) == (first.stdout, first.stderr), line
    assert list_oracle.document(_listed(scenario, "list -f json"))["ok"] is True


def test_a_list_that_cannot_answer_refuses_and_writes_nothing(scenario: Scenario) -> None:
    unknown = _listed(scenario, "list -t no-such-harness", exit=2)
    assert unknown.stderr.splitlines() == [
        "[x] Unknown target: no-such-harness (see 'apm targets')"
    ]
    missing = _listed(scenario, "list no-such-item", exit=1)
    assert missing.stdout.splitlines()[0] == "no-such-item: not found"
    nowhere = _listed(scenario, "list ./no-such-folder", exit=1)
    assert nowhere.stdout.splitlines()[0] == "[x] No agent config found in ./no-such-folder"


def _statuses(result) -> dict[str, str]:
    return {
        os.path.realpath(location["path"]): location["status"]
        for item in list_oracle.document(result)["items"]
        for location in item["locations"]
    }


def _apm_copies(scenario: Scenario) -> set[str]:
    paths = set(recorded_paths(scenario.lock_path, scenario.deploy_root).values())
    return {p for p in paths if not any(p.startswith(f"{o}/") for o in paths)}


@pytest.mark.home_harnesses  # list detection reads the developer's harness homes
def test_list_reflects_the_lifecycle_state(scenario: Scenario) -> None:
    planted = plant(scenario.world.home)
    (untracked,) = (os.path.realpath(path.parent) for path in planted)

    copies = _apm_copies(scenario)
    assert copies, "precondition: the install recorded no copy"
    statuses = _statuses(_listed(scenario, "list -f json"))
    assert {path: statuses.get(path) for path in copies} == dict.fromkeys(copies, "locked")
    assert statuses[untracked] == "untracked"

    edited = sorted(p for p in Path(sorted(copies)[0]).rglob("*") if p.is_file())[0]
    original = edited.read_bytes()
    relative = edited.relative_to(os.path.realpath(scenario.deploy_root)).as_posix()
    scenario.user_write(relative, original.decode("ascii") + "\nlocal edit\n")
    statuses = _statuses(_listed(scenario, "list -f json"))
    assert statuses[sorted(copies)[0]] == "modified"
    edited.write_bytes(original)
    scenario.release_user_write(relative)

    scenario.run(f"uninstall {_PACKAGE}")
    statuses = _statuses(_listed(scenario, "list -f json"))
    assert not copies & set(statuses), sorted(copies & set(statuses))
    assert statuses[untracked] == "untracked"
    assert {path: path.read_bytes() for path in planted} == planted


_READ_PROBE = """
import atexit, os, sys
reads = set()
def hook(event, args):
    if event == "open":
        path, mode, flags = args
        if isinstance(path, (str, bytes, os.PathLike)) and not (
            isinstance(mode, str) and any(c in mode for c in "wax+")
        ):
            reads.add(os.path.realpath(os.fsdecode(path)))
    elif event in ("os.scandir", "os.listdir") and args and args[0] is not None:
        if isinstance(args[0], (str, bytes, os.PathLike)):
            reads.add(os.path.realpath(os.fsdecode(args[0])))
sys.addaudithook(hook)
@atexit.register
def report_reads():
    roots = tuple(os.path.realpath(root) for root in os.environ["LIST_READ_ROOTS"].split(os.pathsep))
    seen = sorted(path for path in reads if path.startswith(roots))
    os.write(2, ("\\nREADS=" + repr(seen) + "\\n").encode())
"""


def _reads(scenario: Scenario, *args: str) -> set[str]:
    world = scenario.world
    roots = os.pathsep.join((str(world.project), str(world.home)))
    child = subprocess.run(
        [*apm_command(instrumented=True), "list", *args],
        cwd=world.project,
        env=startup_env({**world.env, "LIST_READ_ROOTS": roots}, _READ_PROBE, world.root / "reads"),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert child.returncode == 0, child.stderr
    found = [line for line in child.stderr.splitlines() if line.startswith("READS=")]
    assert len(found) == 1, child.stderr[-2000:]
    return set(ast.literal_eval(found[0].partition("=")[2]))


def _absolute(folder: str, scenario: Scenario) -> str:
    world = scenario.world
    if folder.startswith("./"):
        return os.path.realpath(world.project / folder[2:])
    if folder.startswith("~/"):
        return os.path.realpath(world.home / folder[2:])
    return os.path.realpath(folder)


def _skills_dir(name: str, *, user: bool) -> str:
    """Where target *name* deploys skills, relative to its scope root (registry data)."""
    profile = KNOWN_TARGETS[name].for_scope(user_scope=user)
    mapping = profile.primitives["skills"]
    return f"{mapping.deploy_root or profile.root_dir}/{mapping.subdir}"


def _elsewhere(scenario: Scenario, folders: tuple[str, ...]) -> Path:
    """A hand-placed skill in another detected harness's user folder, outside *folders*."""
    detected = list_oracle.document(_listed(scenario, "list -f json"))["context"]["harnesses"]
    home = Path(scenario.world.home)
    for name in detected:
        if name == _target() or "skills" not in KNOWN_TARGETS[name].primitives:
            continue
        skill = home / _skills_dir(name, user=True) / "list-planted-elsewhere"
        if not any(_under(str(skill), folder) for folder in folders):
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: list-planted-elsewhere\ndescription: by hand\n---\nhand\n",
                encoding="ascii",
            )
            return skill
    raise AssertionError(f"no detected harness folder outside {folders}")


def _under(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


@pytest.mark.home_harnesses  # list detection reads the developer's harness homes
def test_target_is_a_filter_over_the_unfiltered_list(scenario: Scenario) -> None:
    plant(scenario.world.home)
    target = _target()
    _, folders = harness_folders(
        [target], cwd=Path(scenario.world.project), home=Path(scenario.world.home)
    )
    outside = os.path.realpath(_elsewhere(scenario, folders))
    every = list_oracle.rows(_listed(scenario, "list").stdout)
    assert outside in {_absolute(row[0], scenario) + "/" + row[1] for row in every}
    narrowed = list_oracle.rows(_listed(scenario, f"list -t {target}").stdout)

    def kept(row: tuple[str, ...]) -> bool:
        return any(_under(_absolute(row[0], scenario), folder) for folder in folders)

    assert narrowed == [row for row in every if kept(row)]
    assert narrowed, "precondition: the target keeps at least one copy"
    assert _reads(scenario, "-t", target) <= _reads(scenario)


def test_every_copy_is_one_row_under_its_folder(lifecycle_world: World) -> None:
    """P-LAW-list.one_row_per_copy: one item deployed for two targets is two rows."""
    first = _target()
    mine = _skills_dir(first, user=False)
    second = next(
        name
        for name, *_ in harness_contract.applicable("HC-LIST-01", harness_contract.PROJECT)
        if "skills" in KNOWN_TARGETS[name].primitives and _skills_dir(name, user=False) != mine
    )
    run = Scenario(lifecycle_world, [_PACKAGE], targets=(first, second))
    run.run(f"install {_PACKAGE}")
    doc = list_oracle.document(_listed(run, "list -f json").stdout)
    locations = [
        (item["kind"], os.path.realpath(location["path"]), location.get("entry"))
        for item in doc["items"]
        for location in item["locations"]
    ]
    assert len(locations) == len(set(locations))
    assert any(len(item["locations"]) > 1 for item in doc["items"]), "precondition"
    rows = list_oracle.rows(_listed(run, "list").stdout)
    assert len(rows) == len(locations)
    assert {(row[0], row[1]) for row in rows} >= {
        (f"./{_skills_dir(name, user=False)}", "p-skill") for name in (first, second)
    }
