"""APMLifecycle: a bundle build never reads back a manifest the same pack writes (#5737).

PROMISE: P-OWN-pack-plugin-manifests, P-INV-I2, P-INV-I5 -- ``apm pack`` keeps its
project manifest write rule (write when absent, skip when present), but a bundle build
never reads, as input, a manifest this pack's ``targets:`` make APM write
(``.claude-plugin/plugin.json``, ``.github/plugin/plugin.json``). The bundle manifest
comes from ``apm.yml`` or a root ``plugin.json``, so an ``apm.yml`` edit reaches the next
bundle, two packs of an unchanged project give the same bundle, and a skipped manifest
that differs from ``apm.yml`` is named once (source: issue #5737 accepted scope,
docs reference/cli/pack.md).
CELL: OP=pack,pack SRC=git PRIM=skills TGT=claude|claude+copilot FORMAT=claude-plugin
SEED=none|generated-by-earlier-apm|authored-look-alike|root-plugin-json
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-pack-plugin-manifests", "P-INV-I2", "P-INV-I5"),
]

_CLAUDE = Path(".claude-plugin") / "plugin.json"
_NOTE = (
    "{} differs from apm.yml; the bundle manifest comes from apm.yml. "
    "Move custom fields to a root plugin.json to keep them."
)
_SKIPPED = "already exists; skipping plugin.json generation"
_HAND_EDIT = "Update the version in"


def _dependency(world: MarketplacePackWorld) -> str:
    dependency = world.isolated.package_root / "deppkg"
    write(dependency / "apm.yml", "name: deppkg\nversion: 1.0.0\ndescription: d\n")
    write(dependency / ".apm" / "skills" / "depskill" / "SKILL.md", skill_md("depskill"))
    _, commit = world.publish("deppkg", dependency)
    return commit.sha


def _producer(
    world: MarketplacePackWorld,
    ref: str,
    *,
    description: str,
    version: str = "1.0.0",
    targets: tuple[str, ...] = ("claude",),
) -> Path:
    """A package with its own skill and one git dependency; rewriting it edits apm.yml."""
    root = world.isolated.work_root / "packer"
    root.mkdir(parents=True, exist_ok=True)
    for marker in {"claude": ".claude", "copilot": ".github"}.values():
        (root / marker).mkdir(exist_ok=True)
    dump_yaml(
        {
            "name": "packer",
            "version": version,
            "description": description,
            "license": "MIT",
            "targets": list(targets),
            "dependencies": {"apm": [{"git": remote_url("deppkg"), "ref": ref}]},
        },
        root / "apm.yml",
    )
    write(root / ".apm" / "skills" / "own" / "SKILL.md", skill_md("own"))
    return root


def _pack(world: MarketplacePackWorld, producer: Path, out: Path) -> str:
    return output(world.apm(producer, "pack", "-o", str(out)))


def _bundled(out: Path, version: str = "1.0.0") -> Path:
    return out / f"packer-{version}" / "plugin.json"


def _stable(tree: dict[str, bytes]) -> dict[str, bytes]:
    """Drop the pack timestamp, which is metadata rather than bundle content."""
    return {
        rel: re.sub(rb"packed_at: '[^']*'", b"", data) if rel.endswith("apm.lock.yaml") else data
        for rel, data in tree.items()
    }


def test_an_apm_yml_edit_reaches_the_next_bundle(tmp_path: Path, apm_binary_path: Path) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    ref = _dependency(world)
    producer = _producer(world, ref, description="first")
    world.apm(producer, "install", "--no-policy")

    _pack(world, producer, tmp_path / "out1")
    written = (producer / _CLAUDE).read_bytes()
    unchanged = _pack(world, producer, tmp_path / "out2")
    # The written manifest matches apm.yml: the skip warning stays, no note.
    assert _SKIPPED in unchanged, unchanged
    assert _NOTE.format(_CLAUDE.as_posix()) not in unchanged, unchanged

    _producer(world, ref, description="second", version="1.0.1")
    edited = _pack(world, producer, tmp_path / "out3")

    manifest = json.loads(_bundled(tmp_path / "out3", "1.0.1").read_text(encoding="utf-8"))
    assert manifest["description"] == "second", edited
    assert manifest["version"] == "1.0.1", edited
    assert _HAND_EDIT not in edited, edited
    assert edited.count(_NOTE.format(_CLAUDE.as_posix())) == 1, edited
    assert _SKIPPED in edited, edited
    # The repository copy keeps its bytes until --force.
    assert (producer / _CLAUDE).read_bytes() == written
    bundle = tmp_path / "out3" / "packer-1.0.1"
    assert (bundle / "skills" / "depskill" / "SKILL.md").is_file(), sorted(bundle.rglob("*"))
    assert (bundle / "skills" / "own" / "SKILL.md").is_file(), sorted(bundle.rglob("*"))


def test_a_generated_copilot_manifest_is_not_read_back(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    ref = _dependency(world)
    targets = ("claude", "copilot")
    producer = _producer(world, ref, description="first", targets=targets)
    world.apm(producer, "install", "--no-policy")
    _pack(world, producer, tmp_path / "out1")

    _producer(world, ref, description="second", targets=targets)
    second = _pack(world, producer, tmp_path / "out2")
    third = _pack(world, producer, tmp_path / "out3")

    assert (
        json.loads(_bundled(tmp_path / "out2").read_text(encoding="utf-8"))["description"]
        == "second"
    ), second
    assert second.count(_NOTE.format(".github/plugin/plugin.json")) == 1, second
    assert _stable(tree_bytes(tmp_path / "out3")) == _stable(tree_bytes(tmp_path / "out2")), third


_SEEDS = {
    # The exact bytes an earlier APM's pack wrote for the first apm.yml.
    "generated-by-earlier-apm": json.dumps(
        {"name": "packer", "version": "1.0.0", "description": "first", "license": "MIT"},
        indent=2,
    )
    + "\n",
    "authored-look-alike": (
        '{"name": "packer", "version": "1.0.0", "description": "first", "license": "MIT"}\n'
    ),
}


@pytest.mark.parametrize("seed", list(_SEEDS))
def test_a_manifest_at_a_written_path_keeps_its_bytes_and_stays_out_of_the_bundle(
    tmp_path: Path, apm_binary_path: Path, seed: str
) -> None:
    """Neither seed can be told apart: both keep their bytes and neither shapes the bundle."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    ref = _dependency(world)
    producer = _producer(world, ref, description="second")
    write(producer / _CLAUDE, _SEEDS[seed])
    world.apm(producer, "install", "--no-policy")
    sources = tree_bytes(producer)

    packed = _pack(world, producer, tmp_path / "out")

    assert tree_bytes(producer) == sources, packed
    assert (
        json.loads(_bundled(tmp_path / "out").read_text(encoding="utf-8"))["description"]
        == "second"
    ), packed
    assert packed.count(_NOTE.format(_CLAUDE.as_posix())) == 1, packed


def test_a_root_plugin_json_still_shapes_the_bundle(tmp_path: Path, apm_binary_path: Path) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    ref = _dependency(world)
    producer = _producer(world, ref, description="second")
    write(
        producer / "plugin.json",
        '{"name": "packer", "description": "authored", "homepage": "https://example.test/p"}\n',
    )
    world.apm(producer, "install", "--no-policy")

    packed = _pack(world, producer, tmp_path / "out")

    manifest = json.loads(_bundled(tmp_path / "out").read_text(encoding="utf-8"))
    assert manifest["description"] == "authored", packed
    assert manifest["homepage"] == "https://example.test/p", packed
    assert "differs from apm.yml" not in packed, packed


def test_the_note_names_the_authored_manifest_the_bundle_reads(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With copilot only, an authored .claude-plugin manifest wins; the note names it."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    ref = _dependency(world)
    producer = _producer(world, ref, description="second", targets=("copilot",))
    write(
        producer / ".github" / "plugin" / "plugin.json",
        '{"name": "packer", "version": "1.0.0", "description": "first"}\n',
    )
    write(producer / _CLAUDE, '{"name": "packer", "description": "authored-claude"}\n')
    world.apm(producer, "install", "--no-policy")

    packed = _pack(world, producer, tmp_path / "out")

    manifest = json.loads(_bundled(tmp_path / "out").read_text(encoding="utf-8"))
    assert manifest["description"] == "authored-claude", packed
    note = (
        ".github/plugin/plugin.json differs from apm.yml; "
        "the bundle manifest comes from .claude-plugin/plugin.json."
    )
    assert packed.count(note) == 1, packed
    assert "the bundle manifest comes from apm.yml" not in packed, packed
