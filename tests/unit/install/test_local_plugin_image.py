"""Integrate reuses a local plugin image only while it still hashes to resolve's digest (#5838)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.plugin_parser import normalize_plugin_directory
from apm_cli.install.local_plugin_image import (
    record_resolved_local_plugin,
    reuse_resolved_local_plugin,
)
from apm_cli.models.validation import PackageType

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "probe", "version": "1.0.0"}), encoding="utf-8"
    )
    skill = root / "skills" / "probe-s0"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: probe-s0\ndescription: d \u2014 x\n---\nBody\n", encoding="utf-8"
    )
    return root


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        existing_lockfile=None,
        update_refs=False,
        local_copy_digests={},
        resolved_local_plugins={},
    )


class _Tree:
    def __init__(self, nodes: dict) -> None:
        self._nodes = nodes

    def get_node(self, key: str):
        return self._nodes.get(key)


def _validate(ctx: SimpleNamespace, nodes: dict) -> None:
    """Resolve's graph: only packages validation accepted reach it."""
    ctx.dependency_graph = SimpleNamespace(dependency_tree=_Tree(nodes))


def _resolved(tmp_path: Path, *, validated: bool = True) -> tuple[SimpleNamespace, Path]:
    """Resolve's half: copy recorded, normalized in place, then validated into the graph."""
    ctx = _ctx()
    image = _plugin(tmp_path / "apm_modules" / "_local" / "probe")
    record_resolved_local_plugin(
        ctx, "probe", SimpleNamespace(marketplace_manifest=None), image, image
    )
    assert "probe" in ctx.resolved_local_plugins
    normalize_plugin_directory(image, image / ".claude-plugin" / "plugin.json")
    node = SimpleNamespace(package=SimpleNamespace(package_path=image))
    _validate(ctx, {"probe": node} if validated else {})
    return ctx, image


def test_unchanged_image_is_reused(tmp_path: Path) -> None:
    ctx, image = _resolved(tmp_path)
    recorded = ctx.resolved_local_plugins["probe"].digests
    reused = reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src")
    assert reused is not None
    digests, package, pkg_type = reused
    assert digests == recorded
    assert pkg_type == PackageType.MARKETPLACE_PLUGIN
    assert package.name == "probe"


def _edit(image: Path) -> None:
    skill = image / "skills" / "probe-s0" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")


def _extra(image: Path) -> None:
    (image / "skills" / "probe-s0" / "extra.md").write_text("x\n", encoding="utf-8")


def _link(image: Path) -> None:
    skill = image / "skills" / "probe-s0" / "SKILL.md"
    outside = image.parent / "outside.md"
    outside.write_text("x\n", encoding="utf-8")
    skill.unlink()
    skill.symlink_to(outside)


@pytest.mark.parametrize(
    "tamper",
    [_edit, _extra, _link],
    ids=["edited", "added", "linked"],
)
def test_image_changed_after_resolve_is_not_reused(tmp_path: Path, tamper) -> None:
    """TOCTOU: any change to the raw image between resolve and integrate re-copies."""
    ctx, image = _resolved(tmp_path)
    tamper(image)
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is None


def test_an_image_this_run_did_not_record_is_not_reused(tmp_path: Path) -> None:
    ctx, image = _resolved(tmp_path)
    assert reuse_resolved_local_plugin(ctx, "other", image, tmp_path / "src") is None


def test_a_record_resolve_did_not_validate_is_not_reused(tmp_path: Path) -> None:
    """Reuse binds to resolve's successful validation, not to the copy."""
    ctx, image = _resolved(tmp_path, validated=False)
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is None


def test_a_validated_node_at_another_path_is_not_reused(tmp_path: Path) -> None:
    """The validated package must be rooted at exactly the recorded destination."""
    ctx, image = _resolved(tmp_path, validated=False)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _validate(ctx, {"probe": SimpleNamespace(package=SimpleNamespace(package_path=elsewhere))})
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is None


def test_an_image_activated_elsewhere_is_not_reused(tmp_path: Path) -> None:
    """Integrate must read the very path resolve recorded as the destination."""
    ctx, image = _resolved(tmp_path)
    moved = tmp_path / "moved"
    image.rename(moved)
    assert reuse_resolved_local_plugin(ctx, "probe", moved, tmp_path / "src") is None


def _root_declared_plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "probe", "version": "1.0.0", "skills": ["./"]}), encoding="utf-8"
    )
    (root / "SKILL.md").write_text("---\nname: root\ndescription: d\n---\nBody\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("declared", ["root", "skills-dir"])
def test_an_image_normalized_under_a_staging_name(tmp_path: Path, declared: str) -> None:
    """Reuse only what normalization named independently of the staging directory."""
    ctx = _ctx()
    staged_root = tmp_path / "staging" / "2a78524dc8e8ad18"
    staged = _root_declared_plugin(staged_root) if declared == "root" else _plugin(staged_root)
    destination = tmp_path / "apm_modules" / "_local" / "probe"
    record_resolved_local_plugin(
        ctx, "probe", SimpleNamespace(marketplace_manifest=None), staged, destination
    )
    normalize_plugin_directory(staged, staged / ".claude-plugin" / "plugin.json")
    destination.parent.mkdir(parents=True)
    staged.rename(destination)
    _validate(ctx, {"probe": SimpleNamespace(package=SimpleNamespace(package_path=destination))})
    reused = reuse_resolved_local_plugin(ctx, "probe", destination, tmp_path / "src")
    # A root-declared skill is named after the staging directory: normalize again.
    assert (reused is None) is (declared == "root")


def _nameless_plugin_with_hooks_and_agents(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"version": "1.0.0"}), encoding="utf-8"
    )
    (root / "agents").mkdir()
    (root / "agents" / "rev.md").write_text("---\nname: rev\ndescription: d\n---\nB\n")
    (root / "hooks").mkdir()
    (root / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}})
    )
    return root


def _plant_slot_in_hooks(image: Path, slot: str) -> None:
    hooks = image / ".apm" / "hooks" / "hooks.json"
    hooks.write_text(hooks.read_text(encoding="utf-8").replace("true", slot), encoding="utf-8")


@pytest.mark.parametrize("shape", ["nameless", "slot-in-nested-file"])
def test_any_synthesized_file_naming_the_staging_slot_refuses_reuse(
    tmp_path: Path, shape: str
) -> None:
    """Every synthesized file is scanned, not only the manifest and top-level metadata."""
    ctx = _ctx()
    slot = "2a78524dc8e8ad18"
    staged = (
        _nameless_plugin_with_hooks_and_agents(tmp_path / "staging" / slot)
        if shape == "nameless"
        else _plugin(tmp_path / "staging" / slot)
    )
    if shape != "nameless":
        (staged / "hooks").mkdir()
        (staged / "hooks" / "hooks.json").write_text(
            json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}})
        )
    destination = tmp_path / "apm_modules" / "_local" / "probe"
    record_resolved_local_plugin(
        ctx, "probe", SimpleNamespace(marketplace_manifest=None), staged, destination
    )
    normalize_plugin_directory(staged, staged / ".claude-plugin" / "plugin.json")
    if shape != "nameless":
        _plant_slot_in_hooks(staged, slot)
    destination.parent.mkdir(parents=True)
    staged.rename(destination)
    _validate(ctx, {"probe": SimpleNamespace(package=SimpleNamespace(package_path=destination))})
    assert reuse_resolved_local_plugin(ctx, "probe", destination, tmp_path / "src") is None


def test_a_synthesized_name_containing_the_staging_slot_refuses_reuse(tmp_path: Path) -> None:
    """The slot is refused anywhere in a synthesized path, not only as a whole segment."""
    ctx = _ctx()
    slot = "2a78524dc8e8ad18"
    staged = _plugin(tmp_path / "staging" / slot)
    destination = tmp_path / "apm_modules" / "_local" / "probe"
    record_resolved_local_plugin(
        ctx, "probe", SimpleNamespace(marketplace_manifest=None), staged, destination
    )
    normalize_plugin_directory(staged, staged / ".claude-plugin" / "plugin.json")
    planted = staged / ".apm" / "skills" / f"{slot}-skill"
    planted.mkdir(parents=True)
    (planted / f"{slot}.md").write_text("x\n", encoding="utf-8")
    destination.parent.mkdir(parents=True)
    staged.rename(destination)
    _validate(ctx, {"probe": SimpleNamespace(package=SimpleNamespace(package_path=destination))})
    assert reuse_resolved_local_plugin(ctx, "probe", destination, tmp_path / "src") is None


def _skill_pairs(image: Path) -> list[tuple[Path, Path]]:
    raw = image / "skills"
    return [
        (path, image / ".apm" / "skills" / path.relative_to(raw))
        for path in sorted(raw.rglob("*"))
        if path.is_file()
    ]


def _counting_skill_copies(image: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Skill files written byte by byte: shutil.copyfile opens each destination for writing."""
    import builtins

    written: list[str] = []
    view = image / ".apm" / "skills"

    def counted_open(file, mode="r", *args, **kwargs):
        if "w" in mode and Path(os.fspath(file)).is_relative_to(view):
            written.append(os.fspath(file))
        return builtins.open(file, mode, *args, **kwargs)

    monkeypatch.setattr(shutil, "open", counted_open, raising=False)
    return written


def _clones_here(directory: Path) -> bool:
    from apm_cli.utils.reflink import clone_file

    probe = directory / "clone-probe"
    probe.write_bytes(b"x")
    try:
        return clone_file(probe, directory / "clone-probe-copy")
    finally:
        for name in ("clone-probe", "clone-probe-copy"):
            (directory / name).unlink(missing_ok=True)


def test_normalize_clones_skill_files_where_the_filesystem_can(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5838 slice 1c: on a clone-capable filesystem no skill file is copied byte by byte."""
    if not _clones_here(tmp_path):
        pytest.skip("this filesystem cannot clone (ext4, Windows): the copy fallback applies")
    image = _plugin(tmp_path / "apm_modules" / "_local" / "probe")
    copied = _counting_skill_copies(image, monkeypatch)
    normalize_plugin_directory(image, image / ".claude-plugin" / "plugin.json")
    assert copied == []
    for raw, view in _skill_pairs(image):
        assert view.read_bytes() == raw.read_bytes()


@pytest.mark.parametrize("clone", ["allowed", "refused"])
def test_a_normalized_skill_view_is_an_independent_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone: str
) -> None:
    """A clone or its copy fallback: same bytes, its own inode, nlink 1 (slice 8's G2 holds)."""
    if clone == "refused":
        monkeypatch.setenv("APM_NO_REFLINK", "1")
    image = _plugin(tmp_path / "apm_modules" / "_local" / "probe")
    normalize_plugin_directory(image, image / ".claude-plugin" / "plugin.json")
    pairs = _skill_pairs(image)
    assert pairs
    for raw, view in pairs:
        assert view.read_bytes() == raw.read_bytes()
        raw_info, view_info = os.lstat(raw), os.lstat(view)
        assert (view_info.st_dev, view_info.st_ino) != (raw_info.st_dev, raw_info.st_ino)
        assert view_info.st_nlink == raw_info.st_nlink == 1
