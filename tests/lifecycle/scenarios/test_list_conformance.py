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

import os
import secrets
import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_VARIABLES
from tests.lifecycle import harness_contract
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.oracles import Evidence
from tests.lifecycle.scenarios._list_kit import Scene, _author, _enable_flag, _installed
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
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-01",
        before,
        result,
        Evidence(json_equal={"@apm_paths": scene.expected_paths(), "schema_version": 1}),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-03.targets"))
def test_hc_list_03_targets(lifecycle_world: World, target, scope) -> None:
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
    file.with_name(file.name + ".aside").unlink()
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": scene.expected_paths()})
    )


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
    scene.apm("install", "--target", f"{other},{target}")
    widened = scene.expected_paths()
    assert set(widened) - set(narrow), f"adding {target} deployed nothing for it"
    scene.set_targets(other)
    scene.apm("install")
    scene.target = target
    # The list follows the ledger the target change left, never a stale one.
    after_change = scene.expected_paths()
    before, result = scene.list_json(*_scope_flag(scope))
    scene.check_witness(
        "HC-LIST-14", before, result, Evidence(json_equal={"@apm_paths": after_change})
    )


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
