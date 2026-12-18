"""apm list conformance witnesses, parametrized only from the contract (#5754).

PROMISE: HC-LIST-01 -- every APM-deployed item for the target at the scope is
listed once, as apm <package> with state ok, at the paths the ledger recorded
(source: docs/src/content/docs/reference/cli/list.md;
tests/lifecycle/harness_contract.py, HC-LIST block).

Targets come from ``harness_contract.applicable``, never from a literal list;
``tests/quality/test_list_conformance_guards.py`` proves a cloned registry
entry is parametrized here with no source edit (QL C6). Only cells the ratchet
lists as ``required`` run; ``HC_DISCOVER=1`` runs every applicable cell.

Oracles are parsed structures only (rule S137): ``Evidence(json_equal=...)``
over ``apm list -f json`` views from ``tests/lifecycle/list_oracle.py``, and
an unchanged durable tree, because ``apm list`` writes nothing. A witness never
matches a pattern over output. The expected values come from the lockfile row
the install wrote, so one assertion holds for every layout.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_VARIABLES
from tests.lifecycle import driver, harness_contract, list_oracle
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.obligations import ENGINE_ONLY_PROBE
from tests.lifecycle.oracles import Evidence
from tests.lifecycle.scenarios._list_kit import (
    COMMAND,
    INSTRUCTION,
    SKILL,
    TEAM,
    Scene,
    _author,
    _enable_flag,
    _installed,
    _real,
    as_git_checkout,
    drop_declared_targets,
    listed_paths,
    receipt_files,
)
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-list.read_only", "P-LAW-list.json_contract", "P-INV-I1"),
]


def _hc(promise_id: str, scope: str | None = None) -> list:
    """(target, scope) params of *promise_id*: required cells, or every applicable one."""
    required = load_ratchet().required
    discover = os.environ.get("HC_DISCOVER") == "1"
    return [
        pytest.param(target, cell_scope, id=f"{target}-{cell_scope}")
        for target, cell_scope in harness_contract.applicable(promise_id, scope=scope)
        if discover or harness_contract.cell_id(promise_id, target, cell_scope) in required
    ]


# -- HC-LIST-01 / HC-LIST-03.targets (read-only; one world per cell, QL C3) -----


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-01"))
def test_hc_list_01(lifecycle_world: World, target, scope) -> None:
    """Declared world: a personal harness's paths come from the overlay receipt (#6608)."""
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-01",
        before,
        result,
        Evidence(json_equal={"@apm_paths": scene.expected_paths(), "schema_version": 1}),
    )


@pytest.mark.home_harnesses  # QL (#6608): home detection stays covered beside the default
@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-01", scope=harness_contract.PROJECT))
def test_hc_list_01_with_home_harnesses(lifecycle_world: World, target, scope) -> None:
    """The same cell with the developer's harness homes present: the home harnesses are
    personal, so list also shows their files, read from the overlay receipt."""
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    personal = listed_paths(receipt_files(lifecycle_world))
    expected = {**scene.expected_paths(), **{_real(scene.deploy_root / r): "ok" for r in personal}}
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-01",
        before,
        result,
        Evidence(json_equal={"@apm_paths": expected, "schema_version": 1}),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-03.targets"))
def test_hc_list_03_targets(lifecycle_world: World, target, scope) -> None:
    """Declared world: a personal harness's paths come from the overlay receipt (#6608)."""
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    expected = {path: (target,) for path in scene.expected_paths()}
    scene.check_witness(
        "HC-LIST-03.targets", before, result, Evidence(json_equal={"@apm_targets": expected})
    )


_FILE_AND_FOLDER_KINDS = ("skills", "instructions", "commands")


def _personal_target() -> str:
    """The first registry target outside the team that deploys a skill, an
    instruction and a command under its own root at project scope (#6608)."""
    return next(
        target
        for target, _ in sorted(
            harness_contract.applicable("HC-LIST-01", scope=harness_contract.PROJECT)
        )
        if target not in TEAM
        and all(
            kind in KNOWN_TARGETS[target].primitives
            and KNOWN_TARGETS[target].primitives[kind].deploy_root is None
            for kind in _FILE_AND_FOLDER_KINDS
        )
    )


def _deployed(root: Path, target: str, kind: str, name: str) -> str:
    mapping = KNOWN_TARGETS[target].primitives[kind]
    leaf = name if kind == "skills" else f"{name}{mapping.extension}"
    return _real(root / KNOWN_TARGETS[target].root_dir / mapping.subdir / leaf)


def test_hc_list_01_a_personal_skill_lists_as_its_folder_and_files_as_files(
    lifecycle_world: World,
) -> None:
    """Only a folder primitive collapses: a personal instruction or command is its file."""
    target, scope = _personal_target(), harness_contract.PROJECT
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    assert scene.personal
    before, result = scene.list_json()
    root = scene.deploy_root
    expected = {
        _deployed(root, target, "skills", SKILL): "ok",
        _deployed(root, target, "instructions", INSTRUCTION): "ok",
        _deployed(root, target, "commands", COMMAND): "ok",
    }
    scene.check_witness("HC-LIST-01", before, result, Evidence(json_equal={"@apm_paths": expected}))


# Negative control (#6608): personal rows exist only through this clone's overlay
# receipt. The same personal install seen from outside git (its .git moved away)
# lists no personal row and writes nothing.


def _ownership(result, expected: Mapping[str, str]) -> dict[str, tuple[str, bool]]:
    """(status, personal) per listed copy among *expected* paths, from the JSON document."""
    return {
        os.path.realpath(location["path"]): (location["status"], item.get("personal") is True)
        for item in list_oracle.document(result)["items"]
        for location in item["locations"]
        if os.path.realpath(location["path"]) in expected
    }


def test_a_personal_copy_lists_as_personal_never_locked(lifecycle_world: World) -> None:
    """F1 (#6608, C2 verifier R4): a receipt-only copy of a personal harness is never
    credited as locked: unchanged it lists as "personal", edited as "modified", and
    every one carries personal: true (ownership, not state)."""
    target, scope = _personal_target(), harness_contract.PROJECT
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    assert scene.personal
    expected = scene.expected_paths()
    _, result = scene.list_json()
    assert _ownership(result, expected) == {path: ("personal", True) for path in expected}

    rel, file = _first_file(scene)
    file.write_bytes(file.read_bytes() + b"\nlocal edit\n")
    _, edited = scene.list_json()
    changed = _real(scene.deploy_root / rel)
    assert _ownership(edited, expected)[changed] == ("modified", True)


def test_a_team_copy_still_lists_as_locked(lifecycle_world: World) -> None:
    """Control: a team harness's copy stays "locked" and carries no personal flag."""
    target, scope = TEAM[0], harness_contract.PROJECT
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    assert not scene.personal
    expected = scene.expected_paths()
    _, result = scene.list_json()
    assert _ownership(result, expected) == {path: ("locked", False) for path in expected}


def test_hc_list_01_outside_git_lists_no_personal_row(lifecycle_world: World) -> None:
    target, scope = _personal_target(), harness_contract.PROJECT
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    assert scene.personal
    expected = scene.expected_paths()
    _, inside = scene.list_json()
    assert list_oracle.JSON_VIEWS["apm_paths"](inside) == expected
    (lifecycle_world.project / ".git").rename(lifecycle_world.project / "moved-git")
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-01", before, result, Evidence(json_equal={"@apm_paths": {}, "schema_version": 1})
    )


# Negative control (#6608, rule (e)): with no ``targets:`` key every harness is the
# team's, so the old rows hold verbatim: the install deploys and locks.


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-01", scope=harness_contract.PROJECT))
def test_hc_list_01_with_no_declared_targets(lifecycle_world: World, target, scope) -> None:
    drop_declared_targets(lifecycle_world)
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-01",
        before,
        result,
        Evidence(json_equal={"@apm_paths": scene.expected_paths(), "schema_version": 1}),
    )


@pytest.mark.parametrize(
    ("target", "scope"), _hc("HC-LIST-03.targets", scope=harness_contract.PROJECT)
)
def test_hc_list_03_targets_with_no_declared_targets(lifecycle_world: World, target, scope) -> None:
    drop_declared_targets(lifecycle_world)
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    expected = {path: (target,) for path in scene.expected_paths()}
    scene.check_witness(
        "HC-LIST-03.targets", before, result, Evidence(json_equal={"@apm_targets": expected})
    )


# -- HC-LIST-02 (mutating; its own world) --------------------------------------


def _first_file(scene: Scene) -> tuple[str, Path]:
    """The first recorded path and one regular file inside it (itself for a file)."""
    rel = scene.recorded()[0]
    path = scene.deploy_root / rel
    if path.is_dir():
        path = sorted(p for p in path.rglob("*") if p.is_file())[0]
    return rel, path


def _first_folder(scene: Scene) -> str | None:
    return next((rel for rel in scene.recorded() if (scene.deploy_root / rel).is_dir()), None)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-02"))
def test_hc_list_02(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    rel, file = _first_file(scene)
    original = file.read_bytes()

    file.write_bytes(original + b"\nlocal edit\n")
    before, result = scene.list_json()
    edited = scene.expected_paths(changed={rel: "modified"})
    scene.check_witness("HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": edited}))

    file.unlink()
    before, result = scene.list_json()
    gone = "missing" if not (scene.deploy_root / rel).exists() else "modified"
    deleted = scene.expected_paths(changed={rel: gone})
    scene.check_witness("HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": deleted}))
    file.write_bytes(original)

    folder = _first_folder(scene)
    if folder is not None:
        extra = scene.deploy_root / folder / "assets" / "extra.md"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("extra\n", encoding="utf-8")
        before, result = scene.list_json()
        grown = scene.expected_paths(changed={folder: "modified"})
        scene.check_witness(
            "HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": grown})
        )
        extra.unlink()
        extra.parent.rmdir()

    file.write_bytes(original + b"\nlocal edit\n")
    file.rename(file.with_name(file.name + ".aside"))
    scene.apm("install", scene.spec, "--target", target)
    # Negative control (#6608): the developer's set-aside copy is never touched.
    assert file.with_name(file.name + ".aside").read_bytes() == original + b"\nlocal edit\n"
    file.with_name(file.name + ".aside").unlink()
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": scene.expected_paths()})
    )
    if scene.personal and (scene.deploy_root / rel).is_dir():
        _an_unreceipted_folder_stays_the_users(scene, target, scene.deploy_root / rel, file.name)


def _an_unreceipted_folder_stays_the_users(scene, target, folder: Path, name: str) -> None:
    """Negative control (#6608): the same folder with no receipt entry is the user's,
    so the install still withholds the personal harness there: its bytes stay and
    nothing is added to it."""
    state = scene.world.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["receipt"]["files"] = {}
    state.write_text(json.dumps(data), encoding="utf-8")
    shutil.rmtree(folder)
    folder.mkdir()
    (folder / name).write_bytes(b"the user's own skill\n")

    scene.apm("install", scene.spec, "--target", target)

    assert (folder / name).read_bytes() == b"the user's own skill\n"
    assert sorted(path.name for path in folder.rglob("*")) == [name], "APM wrote into it"


def _scope_flag(scope: str) -> tuple[str, ...]:
    return ("-g",) if scope == harness_contract.USER else ()


# -- HC-LIST-13 (mutating; its own world) --------------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-13"))
def test_hc_list_13(lifecycle_world: World, target, scope) -> None:
    """A fresh clone: lock and ledger kept, deployed files and modules gone."""
    scene = _installed(lifecycle_world, target, scope)
    for rel in scene.recorded():
        path = scene.deploy_root / rel
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    modules = scene.manifest_root / "apm_modules"
    if modules.is_dir():
        shutil.rmtree(modules)
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-13",
        before,
        result,
        Evidence(json_equal={"@apm_paths": scene.expected_paths(state="missing")}),
    )


# -- HC-LIST-14 (mutating; its own world) --------------------------------------


def _declare_also(scene: Scene, name: str, *, team: str) -> None:
    """Widen the team by *name* (#6608): an undeclared --target harness is personal
    (receipted, never locked; test_team_overlay pins that reading). The team is the
    declared one, else the harness this world installed (the lock's, inferred)."""
    if scene.scope != harness_contract.PROJECT:
        return
    manifest = yaml.safe_load((scene.manifest_root / "apm.yml").read_text(encoding="utf-8"))
    declared = (manifest or {}).get("targets")
    current = list(declared) if declared is not None else [team]
    if name not in current:
        scene.set_targets(*current, name)


def _other(target: str, scope: str) -> str:
    """Another in-all target whose recorded paths differ (registry data only)."""
    root = KNOWN_TARGETS[target].root_dir
    return next(
        name
        for name, _ in harness_contract.applicable("HC-LIST-01", scope)
        if name != target
        and KNOWN_TARGETS[name].capability.in_all
        and KNOWN_TARGETS[name].root_dir != root
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-14"))
def test_hc_list_14(lifecycle_world: World, target, scope) -> None:
    other = _other(target, scope)
    scene = _installed(lifecycle_world, other, scope)
    narrow = scene.expected_paths()
    _enable_flag(lifecycle_world, target)
    _declare_also(scene, other, team=other)
    _declare_also(scene, target, team=other)
    scene.apm("install", "--target", f"{other},{target}")
    widened = scene.expected_paths()
    assert set(widened) - set(narrow), f"adding {target} deployed nothing for it"
    scene.set_targets(other)
    scene.apm("install")
    if scope == harness_contract.PROJECT:
        # The product remembers exactly the harness the world's narrowing dropped (T13);
        # the oracle's set comes from the declared history, never from product state.
        assert scene.left == {target}, scene.left
        assert scene.product_left_team() == scene.left, scene.product_left_team()
    scene.target = target
    # The list follows the ledger the target change left, never a stale one. The
    # dropped harness left the team and is no personal one: the lock is the ledger.
    after_change = scene.expected_paths(personal=False)
    before, result = scene.list_json(*_scope_flag(scope))
    scene.check_witness(
        "HC-LIST-14", before, result, Evidence(json_equal={"@apm_paths": after_change})
    )


def _same_root_pair() -> tuple[str, str]:
    """(detected, opt_in): two registry harnesses deploying under one root folder, only
    the first on auto-detect's allowlist (registry data only, never a harness name)."""
    from apm_cli.core.target_detection import SIGNAL_SCAN_ORDER

    listed = {
        name for name, _ in harness_contract.applicable("HC-LIST-01", harness_contract.PROJECT)
    }
    pairs = sorted(
        (a, b)
        for a, first in KNOWN_TARGETS.items()
        for b, second in KNOWN_TARGETS.items()
        if a != b and {a, b} <= listed and first.root_dir and first.root_dir == second.root_dir
        if a in SIGNAL_SCAN_ORDER and b not in SIGNAL_SCAN_ORDER
    )
    assert pairs, (
        "the T13 left_team precision cells need a detected/opt-in harness pair sharing a "
        "root folder; the registry has none, so re-derive the cells, never drop them"
    )
    return pairs[0]


def _narrowed(world: World, target: str, other: str | None = None) -> Scene:
    """Team [other, target] installed, then narrowed back to [other] (project scope)."""
    other = other or _other(target, harness_contract.PROJECT)
    scene = _installed(world, other, harness_contract.PROJECT)
    _enable_flag(world, target)
    _declare_also(scene, other, team=other)
    _declare_also(scene, target, team=other)
    scene.apm("install", "--target", f"{other},{target}")
    scene.set_targets(other)
    scene.apm("install")
    return scene


def test_dropping_grok_build_never_remembers_its_same_root_sibling(lifecycle_world: World) -> None:
    """T13 precision (QL): left_team marks a harness by its lock records' target. Two
    harnesses share one root (grok-build and grok-cloud share .grok today); dropping the
    detected one remembers it only."""
    detected, _opt_in = _same_root_pair()
    scene = _narrowed(lifecycle_world, detected)
    assert scene.left == {detected}, scene.left
    assert scene.product_left_team() == {detected}, scene.product_left_team()
    state = lifecycle_world.project / ".git" / "apm" / "harness-overlay.json"
    assert json.loads(state.read_text(encoding="utf-8"))["left_team"] == [detected]


def test_dropping_grok_cloud_keeps_grok_build_a_personal_candidate(lifecycle_world: World) -> None:
    """The mirror (QL, the real T13 risk): dropping the opt-in harness never puts its
    detected same-root sibling in left_team, so a developer's untracked root folder still
    reads the detected one as personal."""
    detected, opt_in = _same_root_pair()
    scene = _narrowed(lifecycle_world, opt_in)
    assert scene.product_left_team() == {opt_in}, scene.product_left_team()
    (lifecycle_world.project / KNOWN_TARGETS[detected].root_dir).mkdir(exist_ok=True)
    result = scene.apm("install")
    assert f"{detected} yours" in " ".join(result.stdout.split()), result.stdout


@pytest.mark.parametrize("lock", ["legacy", "upgraded"])
def test_a_legacy_lock_keeps_the_root_fallback_until_its_records_name_a_harness(
    lifecycle_world: World, lock: str
) -> None:
    """QL: an older lock's records name no harness (flat deployed_files; a path under a
    shared root reads "legacy"), so dropping the opt-in harness falls back to the root
    rule (its detected same-root sibling). One install rewrites the lock with real record
    targets (a zero-step upgrade); from then on a narrowing remembers exactly the
    dropped harness."""
    world = lifecycle_world
    detected, opt_in = _same_root_pair()
    other = _other(opt_in, harness_contract.PROJECT)
    scene = _installed(world, other, harness_contract.PROJECT)
    _enable_flag(world, opt_in)
    scene.set_targets(other, opt_in)
    scene.apm("install")
    lock_path = world.project / "apm.lock.yaml"
    data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    assert data.pop("deployments"), "the install recorded no deployment"
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    if lock == "upgraded":
        scene.apm("install")
        upgraded = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
        assert any(row["target"] == opt_in for row in upgraded["deployments"])

    before = scene.product_left_team()  # the upgrade run itself still read the old lock

    scene.set_targets(other)
    scene.apm("install")

    # What the narrowing run remembers: the root fallback, else exactly the dropped harness.
    added = scene.product_left_team() - before
    assert scene.left == {opt_in}, scene.left
    assert added == ({detected} if lock == "legacy" else scene.left), added


# -- HC-LIST-08 (read-only) ----------------------------------------------------


def _reads(path: str, scene: Scene) -> tuple[str, ...]:
    from apm_cli.lens.readers import harnesses_for

    ctx = {"cwd": str(scene.world.project), "home": str(scene.world.home), "env": scene.world.env}
    return harnesses_for(path, scene.scope, ctx)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-08"))
def test_hc_list_08(lifecycle_world: World, target, scope) -> None:
    other = _other(target, scope)
    scene = _installed(lifecycle_world, target, scope)
    written = scene.expected_paths()
    _declare_also(scene, target, team=target)
    _declare_also(scene, other, team=target)
    scene.apm("install", "--target", f"{target},{other}")
    both = scene.expected_paths()
    assert set(both) - set(written), f"adding {other} deployed nothing for it"
    expected = {
        path: state
        for path, state in both.items()
        if path in written or target in _reads(path, scene)
    }
    before, result = scene.list_json("-t", target, *_scope_flag(scope))
    scene.check_witness("HC-LIST-08", before, result, Evidence(json_equal={"@apm_paths": expected}))


# -- HC-LIST-07 (user scope only, read-only) -----------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-07"))
def test_hc_list_07(lifecycle_world: World, target, scope) -> None:
    world = lifecycle_world
    variable = USER_ROOT_VARIABLES.get(target)
    if variable is not None:
        root = world.root / "user-root-variable"
        root.mkdir()
        world.env[variable.env_var] = str(root)
    scene = _installed(world, target, scope)
    expected = scene.expected_paths()
    if variable is not None:
        # The variable replaces the default root: nothing lands under the default.
        default = os.path.realpath(world.home / variable.default_dir)
        assert not any(path.startswith(f"{default}/") for path in expected), expected
    project = os.path.realpath(world.project)
    assert not any(path.startswith(f"{project}/") for path in expected), expected
    before, result = scene.list_json("-g")
    scene.check_witness("HC-LIST-07", before, result, Evidence(json_equal={"@apm_paths": expected}))


# -- HC-LIST-06 (read-only; canaries) ------------------------------------------

MCP_SERVER = "hc-list-mcp"


def _canaries() -> dict[str, str]:
    return {part: f"canary{part}{secrets.token_hex(12)}" for part in ("arg", "env", "cmd")}


def _with_mcp(scene: Scene, canary: Mapping[str, str]) -> None:
    manifest = scene.package / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {
        "name": MCP_SERVER,
        "registry": False,
        "transport": "stdio",
        "command": canary["cmd"],
        "args": [canary["arg"]],
        "env": {"HC_LIST_TOKEN": canary["env"]},
    }
    data.setdefault("dependencies", {})["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _config_files(scene: Scene) -> list[Path]:
    """Files under the deploy root that carry the server name after install."""
    needle = MCP_SERVER.encode()
    roots = {scene.deploy_root, scene.world.home}
    return sorted(
        path
        for root in roots
        for path in root.rglob("*")
        if path.is_file()
        and "apm_modules" not in path.parts
        and not path.is_relative_to(scene.package)
        and not path.is_relative_to(scene.world.apm_home)
        and path.name not in ("apm.yml", "apm.lock.yaml")
        and path.name != "apm.lock.yaml"
        and path.stat().st_size < 1_000_000
        and needle in path.read_bytes()
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-06"))
def test_hc_list_06(lifecycle_world: World, target, scope) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    _enable_flag(world, target)
    base = world.root / "hc-src" if scope == harness_contract.USER else world.project / "vendor"
    scene = Scene(world, target, scope, _author(base))
    scene.set_targets(target)
    canary = _canaries()
    _with_mcp(scene, canary)
    scene.apm("install", scene.spec, "--target", target)
    # The server is an executable primitive: approve it, then deploy it.
    scene.apm("approve", scene.spec)
    scene.apm("install", "--target", target)
    files = [f for f in _config_files(scene) if f.suffix in (".json", ".toml", ".yaml", ".yml")]
    assert files, f"[{target}/{scope}] no MCP config carries {MCP_SERVER}"
    layer = "apm-user" if scope == harness_contract.USER else "apm-project"
    expected = {
        (MCP_SERVER, os.path.realpath(f)): (layer, "ok", "entry-fingerprint", True) for f in files
    }
    for extra in ((), ("-v",)):
        before = scene.snapshot()
        result = scene.apm("list", *extra, *_scope_flag(scope))
        scene.check_witness(
            "HC-LIST-06",
            before,
            result,
            Evidence(output_forbids=tuple(canary.values())),
        )
    before, result = scene.list_json(*_scope_flag(scope))
    scene.check_witness(
        "HC-LIST-06",
        before,
        result,
        Evidence(
            json_equal={"@mcp_locations": expected},
            output_forbids=tuple(canary.values()),
        ),
    )


# -- HC-LIST-12 (mutating; its own world) --------------------------------------
#
# A personal profile applied in this checkout is listed from the checkout's
# record (<git-dir>/apm/personal-skills.json). An open probe, a sitecustomize
# audit hook loaded by the real CLI entry, names every open, listdir and scandir
# of the saved definitions' folder (<APM_HOME>/profiles) and of the record's folder,
# or anything under them; a descriptor-relative open or enumeration is resolved
# against the real directory of its descriptor, whatever ancestor it names, and an
# enumeration with no path against the working directory at that moment:
# the record's open is the probe's positive control, so a probe that never
# loaded can never pass.

# The open probe is a sitecustomize that only the engine entry loads; a frozen binary
# loads none. Under the binary driver these cells skip with ENGINE_ONLY_PROBE, the one
# reason the no-skip gate allows them (obligations.BINARY_DRIVER_SKIPS).
_ENGINE_ONLY = pytest.mark.skipif(driver.selected_driver() == "binary", reason=ENGINE_ONLY_PROBE)
_PROFILE = "hc-mine"
_PERSONAL_SKILL = "hc-personal-skill"
_OPEN_LOG = "APM_TEST_OPEN_LOG"
_OPEN_WATCH = "APM_TEST_OPEN_WATCH"
_OPEN_PROBE = """
import os as _probe_os

_PROBE_LOG = _probe_os.environ.get("APM_TEST_OPEN_LOG")
if _PROBE_LOG:
    import atexit as _probe_atexit
    import sys as _probe_sys

    _PROBE_WATCH = tuple(
        p for p in _probe_os.environ.get("APM_TEST_OPEN_WATCH", "").split(_probe_os.pathsep) if p
    )
    _PROBE_SEEN = []

    def _probe_fd_dir(fd):
        # The real directory of an open descriptor (Linux /proc, macOS F_GETPATH).
        try:
            return _probe_os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            pass
        try:
            import fcntl

            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
            return _probe_os.fsdecode(raw.split(bytes(1), 1)[0])
        except (AttributeError, ImportError, OSError):
            return None

    def _probe_note(full):
        if any(full == root or full.startswith(root + _probe_os.sep) for root in _PROBE_WATCH):
            _PROBE_SEEN.append(full)

    def _probe_text(path):
        if isinstance(path, _probe_os.PathLike):
            path = _probe_os.fspath(path)
        if isinstance(path, bytes):
            path = _probe_os.fsdecode(path)
        return path if isinstance(path, str) and path else None

    def _probe(event, args):
        if event not in ("open", "os.listdir", "os.scandir") or not args:
            return
        if isinstance(args[0], int) and event != "open":
            folder = _probe_fd_dir(args[0])  # an enumeration through a descriptor
            if folder:
                _probe_note(folder)
            return
        if args[0] is None and event != "open":
            # listdir() / scandir() with no path enumerate the current directory.
            _probe_note(_probe_os.getcwd())
            return
        path = _probe_text(args[0])
        if path:
            _probe_note(_probe_os.path.abspath(path))

    # The open audit event omits dir_fd: a descriptor-relative open is also noted
    # against the real directory of its descriptor, whatever ancestor it names.
    _probe_os_open = _probe_os.open

    def _probe_open(path, flags, mode=0o777, *, dir_fd=None):
        text = _probe_text(path)
        if dir_fd is not None and text and not _probe_os.path.isabs(text):
            folder = _probe_fd_dir(dir_fd)
            if folder:
                _probe_note(_probe_os.path.normpath(_probe_os.path.join(folder, text)))
        return _probe_os_open(path, flags, mode, dir_fd=dir_fd)

    def _probe_flush():
        with open(_PROBE_LOG, "w", encoding="utf-8") as handle:
            handle.write("\\n".join(_PROBE_SEEN))

    _probe_os.open = _probe_open
    _probe_sys.addaudithook(_probe)
    _probe_atexit.register(_probe_flush)
"""
# The seeded fault of list-12-reads-profiles-yml (tests/lifecycle/mutations/list.yaml):
# the personal layer also reads the saved definitions. {read} is one way to read them:
# the owner's loader, an enumeration of the folder (by path or as the working
# directory), or a read relative to the fd of the folder or of an ancestor.
_READS_DEFINITION = """
import os as _fault_os

import apm_cli.lens.personal_layer as _layer

_listed = _layer.read_personal_layer


def _reads_definition(cwd):
    from apm_cli.personal.store import load_profile, profiles_dir

    layer, applied = _listed(cwd)
    for name in applied:
        try:
            {read}
        except Exception:
            pass
    return layer, applied


_layer.read_personal_layer = _reads_definition
"""
_FAULT_READS = {
    "loader": 'load_profile(name.split(":", 1)[1])',
    "enumeration": "_fault_os.listdir(profiles_dir())",
    "dir-fd": (
        "fd = _fault_os.open(profiles_dir(), _fault_os.O_RDONLY); "
        '_fault_os.close(_fault_os.open(name.split(":", 1)[1] + ".yml", _fault_os.O_RDONLY, '
        "dir_fd=fd)); _fault_os.close(fd)"
    ),
    "ancestor-dir-fd": (
        "fd = _fault_os.open(profiles_dir().parent, _fault_os.O_RDONLY); "
        '_fault_os.close(_fault_os.open("profiles/" + name.split(":", 1)[1] + ".yml", '
        "_fault_os.O_RDONLY, dir_fd=fd)); _fault_os.close(fd)"
    ),
    "cwd-enumeration": (
        "back = _fault_os.getcwd(); _fault_os.chdir(profiles_dir()); "
        "_fault_os.listdir(); _fault_os.chdir(back)"
    ),
    "cwd-scandir": (
        "back = _fault_os.getcwd(); _fault_os.chdir(profiles_dir()); "
        "list(_fault_os.scandir()); _fault_os.chdir(back)"
    ),
}
# What the probe must see under <APM_HOME>/profiles for each fault form.
_FAULT_SEEN = {
    "loader": ("definition",),
    "enumeration": ("folder",),
    "dir-fd": ("folder", "definition"),
    "ancestor-dir-fd": ("definition",),
    "cwd-enumeration": ("folder",),
    "cwd-scandir": ("folder",),
}


def _with_site_hook(scene: Scene, source: str) -> None:
    """Put a sitecustomize running *source* first on the world's PYTHONPATH.

    Python loads only the first sitecustomize, so the world's own one runs first.
    """
    hook = scene.world.root / "open-probe-site"
    hook.mkdir(exist_ok=True)
    existing = scene.world.env.get("PYTHONPATH", "")
    first = [
        Path(entry) / "sitecustomize.py"
        for entry in existing.split(os.pathsep)
        if entry and entry != str(hook) and (Path(entry) / "sitecustomize.py").is_file()
    ]
    head = first[0].read_text(encoding="utf-8") if first else ""
    (hook / "sitecustomize.py").write_text(head + "\n\n" + source, encoding="utf-8")
    if existing.split(os.pathsep)[0] != str(hook):
        scene.world.env["PYTHONPATH"] = os.pathsep.join(p for p in (str(hook), existing) if p)


def _personal_package(root: Path) -> Path:
    package = root / "hc-personal-pkg"
    skill = package / ".apm" / "skills" / _PERSONAL_SKILL
    skill.mkdir(parents=True)
    (package / "apm.yml").write_text("name: hc-personal-pkg\nversion: 1.0.0\n", encoding="ascii")
    (skill / "SKILL.md").write_text(
        f"---\nname: {_PERSONAL_SKILL}\ndescription: hc\n---\n\nmine\n", encoding="ascii"
    )
    return package


def _profiles_dir(scene: Scene) -> Path:
    return scene.world.apm_home / "profiles"


def _record_dir(scene: Scene) -> Path:
    return scene.world.project / ".git" / "apm"


def _applied(scene: Scene) -> tuple[dict, Path]:
    """Team-installed at *scene*, then a saved personal profile applied: expected @items."""
    team = list_oracle.json_view(scene.apm("list", "-f", "json"), "@items")
    ignore = scene.world.project / ".gitignore"
    previous = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    ignore.write_text(previous + "hc-personal-*/\n", encoding="ascii")
    package = _personal_package(scene.world.root / "personal")
    scene.apm("profile", "save", _PROFILE, str(package))
    scene.apm("profile", "apply", _PROFILE)
    assert (_profiles_dir(scene) / f"{_PROFILE}.yml").is_file()
    assert (_record_dir(scene) / "personal-skills.json").is_file()
    return {**team, _personal_key(package): "ok"}, package


def _personal_key(package: Path) -> tuple:
    return ("skill", _PERSONAL_SKILL, "project", "apm-profile", str(package))


def _profile_of(result, package: Path) -> str:
    return list_oracle.items(result)[_personal_key(package)]["source"]["profile"]


def _watched_list(scene: Scene, *args: str):
    """``apm list *args`` under the open probe: (result, opens under each watched folder)."""
    watched = {"profiles": _profiles_dir(scene), "record": _record_dir(scene)}
    roots = {name: tuple({str(path), os.path.realpath(path)}) for name, path in watched.items()}
    log = scene.world.root / f"open-probe-{secrets.token_hex(4)}.log"
    env = scene.world.env
    env[_OPEN_LOG] = str(log)
    env[_OPEN_WATCH] = os.pathsep.join(p for group in roots.values() for p in group)
    try:
        result = scene.apm(*args)
    finally:
        env.pop(_OPEN_LOG)
        env.pop(_OPEN_WATCH)
    assert log.is_file(), "the open probe did not load in the apm process"
    opened = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    return result, {
        name: sorted(
            {
                os.path.realpath(path)
                for path in opened
                if any(path == root or path.startswith(root + os.sep) for root in group)
            }
        )
        for name, group in roots.items()
    }


def _states(scene: Scene) -> dict:
    """``apm list -f json`` and ``apm list`` with the saved definition present,
    under an unreadable profiles folder, and deleted: (json, text, opens) per state."""
    out: dict = {}
    profiles = _profiles_dir(scene)
    out["present"] = (*_watched_list(scene, "list", "-f", "json"), _watched_list(scene, "list"))
    mode = stat.S_IMODE(profiles.stat().st_mode)
    profiles.chmod(0)
    try:
        out["unreadable"] = (
            *_watched_list(scene, "list", "-f", "json"),
            _watched_list(scene, "list"),
        )
    finally:
        profiles.chmod(mode)
    scene.apm("profile", "delete", _PROFILE)
    assert not (profiles / f"{_PROFILE}.yml").exists()
    out["deleted"] = (*_watched_list(scene, "list", "-f", "json"), _watched_list(scene, "list"))
    return out


@_ENGINE_ONLY
@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-12"))
def test_hc_list_12(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    _with_site_hook(scene, _OPEN_PROBE)
    expected, package = _applied(scene)

    states = _states(scene)
    first_json, _, (first_text, _) = states["present"]
    for name, (as_json, json_opens, (as_text, text_opens)) in states.items():
        assert (as_json.returncode, as_text.returncode) == (0, 0), name
        assert list_oracle.json_view(as_json, "@items") == expected, name
        assert _profile_of(as_json, package) == f"personal:{_PROFILE}", name
        assert list_oracle.document(as_json) == list_oracle.document(first_json), name
        assert as_text.stdout == first_text.stdout, name
        assert json_opens["profiles"] == [] and text_opens["profiles"] == [], name
        assert json_opens["record"] and text_opens["record"], f"{name}: probe control"

    # The receipt comes last: only a run whose every state held earns it.
    scene.apm("profile", "save", _PROFILE, str(package))
    before = scene.snapshot()
    result, opens = _watched_list(scene, "list", "-f", "json")
    assert _profile_of(result, package) == f"personal:{_PROFILE}"
    assert opens["profiles"] == []
    # This declared world keeps an overlay state file: list reads it too (#6608).
    assert opens["record"] == sorted(
        os.path.realpath(_record_dir(scene) / name)
        for name in ("harness-overlay.json", "personal-skills.json")
    )
    scene.check_witness("HC-LIST-12", before, result, Evidence(json_equal={"@items": expected}))


@_ENGINE_ONLY
@pytest.mark.parametrize("read", sorted(_FAULT_READS))
def test_hc_list_12_seeded_fault_turns_the_open_probe_red(lifecycle_world: World, read) -> None:
    """Negative control of list-12-reads-profiles-yml: a personal layer that also reads
    the saved definitions keeps list output identical, and only the open probe sees it."""
    target, scope = harness_contract.applicable("HC-LIST-12")[0]
    scene = _installed(lifecycle_world, target, scope)
    _with_site_hook(scene, _OPEN_PROBE)
    expected, _ = _applied(scene)
    clean, clean_opens = _watched_list(scene, "list", "-f", "json")
    assert clean_opens["profiles"] == []

    fault = _READS_DEFINITION.replace("{read}", _FAULT_READS[read])
    _with_site_hook(scene, _OPEN_PROBE + fault)
    faulty, faulty_opens = _watched_list(scene, "list", "-f", "json")

    assert faulty.returncode == 0
    assert list_oracle.json_view(faulty, "@items") == expected
    assert list_oracle.document(faulty) == list_oracle.document(clean)
    profiles = _profiles_dir(scene)
    paths = {"folder": profiles, "definition": profiles / f"{_PROFILE}.yml"}
    assert faulty_opens["profiles"] == sorted(
        os.path.realpath(paths[kind]) for kind in _FAULT_SEEN[read]
    )
