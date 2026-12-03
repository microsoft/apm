"""Integrate reuses a local plugin image only while it still hashes to resolve's digest (#5838)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.plugin_parser import normalize_plugin_directory
from apm_cli.install.local_plugin_image import (
    keep_validated_local_plugins,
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


def _resolved(tmp_path: Path) -> tuple[SimpleNamespace, Path]:
    """Resolve's half: copy recorded, then normalized in place by validation."""
    ctx = _ctx()
    image = _plugin(tmp_path / "apm_modules" / "_local" / "probe")
    record_resolved_local_plugin(ctx, "probe", SimpleNamespace(marketplace_manifest=None), image)
    assert "probe" in ctx.resolved_local_plugins
    normalize_plugin_directory(image, image / ".claude-plugin" / "plugin.json")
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


@pytest.mark.parametrize("tamper", [_edit, _extra, _link], ids=["edited", "added", "linked"])
def test_image_changed_after_resolve_is_not_reused(tmp_path: Path, tamper) -> None:
    """TOCTOU: any change to the raw image between resolve and integrate re-copies."""
    ctx, image = _resolved(tmp_path)
    tamper(image)
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is None


def test_an_image_this_run_did_not_record_is_not_reused(tmp_path: Path) -> None:
    ctx, image = _resolved(tmp_path)
    assert reuse_resolved_local_plugin(ctx, "other", image, tmp_path / "src") is None


class _Tree:
    def __init__(self, nodes: dict) -> None:
        self._nodes = nodes

    def get_node(self, key: str):
        return self._nodes.get(key)


def test_a_record_resolve_did_not_validate_is_dropped(tmp_path: Path) -> None:
    """Reuse binds to resolve's successful validation, not to the copy."""
    ctx, image = _resolved(tmp_path)
    keep_validated_local_plugins(ctx, _Tree({}))
    assert ctx.resolved_local_plugins == {}
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is None


def test_a_record_resolve_validated_is_kept(tmp_path: Path) -> None:
    ctx, image = _resolved(tmp_path)
    node = SimpleNamespace(package=SimpleNamespace(package_path=image))
    keep_validated_local_plugins(ctx, _Tree({"probe": node}))
    assert reuse_resolved_local_plugin(ctx, "probe", image, tmp_path / "src") is not None
