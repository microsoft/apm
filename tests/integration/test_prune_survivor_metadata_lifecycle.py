"""Prune repairs survivor lock metadata in multi-path graphs (#5126).

PROMISE: P-OWN-orphan-package-selection -- after ``apm prune`` removes a
transitive local orphan, every surviving row it walks records the depth,
dev status and declaring parent a fresh resolve of the same manifest would
record, so a following ``apm install --no-frozen`` changes no lockfile bytes
and ``apm install --frozen`` still passes (source: #5126 scope record).
CELL: OP=prune SRC=local PRIM=skill SCOPE=project LOCK=consistent
GRAPH=multi-path (prod and dev chains share a survivor).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-orphan-package-selection", "P-INV-I2", "P-INV-I3"),
]


def _skill_package(root: Path, name: str, deps: tuple[str, ...] = ()) -> None:
    manifest: dict = {"name": name, "version": "1.0.0"}
    if deps:
        manifest["dependencies"] = {"apm": list(deps)}
    root.mkdir(parents=True, exist_ok=True)
    dump_yaml(manifest, root / "apm.yml")
    skill = root / ".apm" / "skills" / f"{name}-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n",
        encoding="utf-8",
    )


def _manifest(world: ReplayWorld, prod: list[str], dev: list[str]) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": prod},
            "devDependencies": {"apm": dev},
        },
        world.project / "apm.yml",
    )


def _row(world: ReplayWorld, name: str) -> dict:
    lock = load_yaml(world.project / "apm.lock.yaml")
    return next(row for row in lock["dependencies"] if row.get("name") == name)


def _alias_chain_world(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    """d -> e -> f and a -> z -> f-link (alias), u alone, p -> s, dev q -> r -> s."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    for path, deps in (
        ("f", ()),
        ("e", ("../f",)),
        ("d", ("../e",)),
        ("z", ("../f-link",)),
        ("a", ("../z",)),
        ("u", ()),
        ("s", ()),
        ("p", ("../s",)),
        ("r", ("../s",)),
        ("q", ("../r",)),
    ):
        _skill_package(vendor / path, path, deps)
    os.symlink("f", vendor / "f-link", target_is_directory=True)
    _manifest(world, ["./vendor/d", "./vendor/a", "./vendor/u", "./vendor/p"], ["./vendor/q"])
    (world.project / ".claude").mkdir()
    world.apm("install")
    return world


def _world(tmp_path: Path, apm_binary_path: Path, packages, prod, dev) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    for path, deps in packages:
        _skill_package(world.project / "vendor" / path, path.rsplit("/", 1)[-1], deps)
    _manifest(world, prod, dev)
    (world.project / ".claude").mkdir()
    world.apm("install")
    return world


def _assert_prune_converges(world: ReplayWorld) -> None:
    """Frozen replay keeps the pruned lock, and so does a fresh resolve."""
    pruned = lock_bytes(world.project)
    world.apm("install", "--frozen")
    assert lock_bytes(world.project) == pruned
    world.apm("install", "--no-frozen")
    assert lock_bytes(world.project) == pruned, (world.project / "apm.lock.yaml").read_text()


def test_prune_recomputes_depth_and_dev_status_of_a_survivor_left_on_the_dev_chain(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """prod d -> e -> f -> g and dev a -> z -> w -> f; dropping d leaves f and g dev-only."""
    world = _world(
        tmp_path,
        apm_binary_path,
        (
            ("g", ()),
            ("f", ("../g",)),
            ("e", ("../f",)),
            ("d", ("../e",)),
            ("w", ("../f",)),
            ("z", ("../w",)),
            ("a", ("../z",)),
        ),
        ["./vendor/d"],
        ["./vendor/a"],
    )
    assert _row(world, "g")["depth"] == 4
    _manifest(world, [], ["./vendor/a"])

    world.apm("prune")

    assert _row(world, "f")["depth"] == 4
    assert _row(world, "g")["depth"] == 5
    assert _row(world, "f").get("is_dev") is True
    assert _row(world, "g").get("is_dev") is True
    assert (world.project / ".claude/skills/g-skill/SKILL.md").is_file()
    _assert_prune_converges(world)


def test_prune_reparents_a_survivor_whose_declaring_parent_was_pruned(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """prod d -> z -> f and dev a -> y -> b -> f: f was recorded under z; after prune, under b."""
    world = _world(
        tmp_path,
        apm_binary_path,
        (
            ("f", ()),
            ("z", ("../f",)),
            ("d", ("../z",)),
            ("b", ("../f",)),
            ("y", ("../b",)),
            ("a", ("../y",)),
        ),
        ["./vendor/d"],
        ["./vendor/a"],
    )
    assert _row(world, "f")["resolved_by"] == "_local/z"
    _manifest(world, [], ["./vendor/a"])

    world.apm("prune")

    assert _row(world, "f")["resolved_by"] == "_local/b"
    assert _row(world, "f")["depth"] == 4
    assert _row(world, "f").get("is_dev") is True
    assert (world.project / ".claude/skills/f-skill/SKILL.md").is_file()
    _assert_prune_converges(world)


def test_prune_keeps_the_chain_when_the_new_parent_identity_is_ambiguous(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """f's only surviving parent is left/z, but right/z is also named z: f keeps e's chain.

    Recording ``resolved_by: _local/z`` would match both z directories, so
    prune keeps f's recorded parent chain and names it instead.
    """
    world = _world(
        tmp_path,
        apm_binary_path,
        (
            ("f", ()),
            ("e", ("../f",)),
            ("d", ("../e",)),
            ("left/z", ("../../f",)),
            ("a", ("../left/z",)),
            ("right/z", ()),
            ("b", ("../right/z",)),
        ),
        ["./vendor/d", "./vendor/a", "./vendor/b"],
        [],
    )
    zs = [
        row
        for row in load_yaml(world.project / "apm.lock.yaml")["dependencies"]
        if row.get("name") == "z"
    ]
    assert len(zs) == 2, zs
    _manifest(world, ["./vendor/a", "./vendor/b"], [])

    pruned = " ".join(world.apm("prune").stdout.split())

    assert "Retained _local/e:" in pruned, pruned
    assert _row(world, "f")["resolved_by"] == "_local/e"
    assert (world.project / ".claude/skills/f-skill/SKILL.md").is_file()
    after = lock_bytes(world.project)
    world.apm("install", "--frozen")
    assert lock_bytes(world.project) == after


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_reparents_a_dev_only_survivor_once_the_alias_chain_is_rekeyed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """s lost its production edge from p and is now reached only through dev q -> r -> s.

    Prune re-keys f's alias row under a -> z (#5435), so d and e are orphans and
    go with u, and no chain is held fail-closed. s is then re-parented under r as
    install records it (#4989) and marked dev-only (#5776). Before #5435 prune
    kept the alias chain and re-parented nothing.
    """
    world = _alias_chain_world(tmp_path, apm_binary_path)
    vendor = world.project / "vendor"
    before = _row(world, "s")
    assert before["resolved_by"] == "_local/p", before
    _skill_package(vendor / "p", "p")
    _manifest(world, ["./vendor/a", "./vendor/p"], ["./vendor/q"])

    pruned = " ".join(world.apm("prune").stdout.split())

    assert "Retained _local/" not in pruned, pruned
    for gone in ("_local/d", "_local/u"):
        assert f"Removed {gone}" in pruned, pruned
    survivor = _row(world, "s")
    assert (survivor["resolved_by"], survivor["depth"], survivor["is_dev"]) == ("_local/r", 3, True)
    assert _row(world, "f")["repo_url"] == "_local/f-link"
    assert (world.project / ".claude/skills/s-skill/SKILL.md").is_file()
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    world.apm("prune")
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_pack_right_after_prune_leaves_out_a_survivor_now_reached_only_through_dev(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5776: production declarations go; f's alias row is re-keyed (#5435), not held.

    Every survivor is now reached only through dev declarations (a moves to
    devDependencies). Prune records each as dev-only, so ``apm pack`` right
    after prune ships none of them, exactly as after the next install.
    """
    world = _alias_chain_world(tmp_path, apm_binary_path)
    _manifest(world, [], ["./vendor/q", "./vendor/a"])
    before = {name: _row(world, name) for name in ("s", "r", "q", "a", "z")}
    assert not before["s"].get("is_dev"), before["s"]

    pruned = " ".join(world.apm("prune").stdout.split())
    assert "Retained _local/" not in pruned, pruned
    assert _row(world, "f")["repo_url"] == "_local/f-link"

    world.apm("pack", "-o", "dist")
    packed = sorted(p.parent.name for p in (world.project / "dist").rglob("SKILL.md"))
    # Decisive: no dev-only dependency's skill is shipped.
    assert not [name for name in packed if name.endswith(("s-skill", "a-skill", "z-skill"))], packed
    for name, row in before.items():
        assert _row(world, name).get("is_dev") is True, name
        # s lost its pruned parent p and is re-parented as before (#4989); on
        # every other survivor only the dev flag changes (#5776 scope).
        if name != "s":
            assert _row(world, name) == {**row, "is_dev": True}, name
