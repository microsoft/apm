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
_POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX links, FIFOs and hardlinks")


@pytest.fixture(autouse=True)
def _private_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build stamps live in the APM cache: keep each test's cache private."""
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "apm-cache"))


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


# -- slice 8: an unchanged plugin re-passed reuses only an image that proves itself


def _sealed_world(tmp_path: Path) -> tuple[Path, Path, Path, str]:
    """A source plugin, its normalized image under ``apm_modules`` and its lock hash."""
    import shutil

    from apm_cli.install.local_plugin_image import stamp_normalized_image
    from apm_cli.install.source_helpers import package_digests

    source = _plugin(tmp_path / "src" / "probe")
    (source / "skills" / "probe-s0" / "references").mkdir()
    (source / "skills" / "probe-s0" / "references" / "r.md").write_text("# r\n", encoding="utf-8")
    modules = tmp_path / "home" / ".apm" / "apm_modules"
    image = modules / "_local" / "probe"
    shutil.copytree(source, image)
    normalize_plugin_directory(image, image / ".claude-plugin" / "plugin.json")
    stamp_normalized_image(image)
    digests = package_digests(_ctx(), source)
    return source, image, modules, digests.legacy or digests.framed


def _verify(source: Path, image: Path, modules: Path, locked: str):
    from apm_cli.install.local_plugin_image import verify_unchanged_local_plugin

    return verify_unchanged_local_plugin(_ctx(), SimpleNamespace(), source, image, modules, locked)


def test_an_unchanged_normalized_image_is_sealed(tmp_path: Path) -> None:
    source, image, modules, locked = _sealed_world(tmp_path)
    seal, reason = _verify(source, image, modules, locked)
    assert reason == ""
    assert set(seal.members) == {
        ".claude-plugin/plugin.json",
        "skills/probe-s0/SKILL.md",
        "skills/probe-s0/references/r.md",
        ".apm/skills/probe-s0/SKILL.md",
        ".apm/skills/probe-s0/references/r.md",
    }


def _link(image: Path) -> None:
    (image / ".apm" / "skills" / "probe-s0" / "linked.md").symlink_to(image / "apm.yml")


def _fifo(image: Path) -> None:
    import os

    os.mkfifo(image / "skills" / "probe-s0" / "pipe")


def _extra_raw(image: Path) -> None:
    (image / "skills" / "probe-s0" / "extra.md").write_text("# extra\n", encoding="utf-8")


def _extra_apm(image: Path) -> None:
    (image / ".apm" / "skills" / "probe-s0" / "planted.md").write_text("# p\n", encoding="utf-8")


def _tampered_apm(image: Path) -> None:
    member = image / ".apm" / "skills" / "probe-s0" / "SKILL.md"
    member.write_bytes(member.read_bytes() + b"\ntampered\n")


def _tampered_manifest(image: Path) -> None:
    (image / "apm.yml").write_bytes((image / "apm.yml").read_bytes() + b"# tampered\n")


def _tampered_receipt(image: Path) -> None:
    (image / ".apm" / ".plugin-skill-sources.json").write_text("{}", encoding="utf-8")


def _tampered_raw_skill(image: Path) -> None:
    member = image / "skills" / "probe-s0" / "SKILL.md"
    member.write_bytes(member.read_bytes().replace(b"Body", b"Bodx"))


def _tampered_raw_reference(image: Path) -> None:
    (image / "skills" / "probe-s0" / "references" / "r.md").write_text("# x\n", encoding="utf-8")


def _tampered_raw_manifest(image: Path) -> None:
    manifest = image / ".claude-plugin" / "plugin.json"
    manifest.write_bytes(manifest.read_bytes().replace(b"probe", b"prob3"))


def _hardlink(image: Path) -> None:
    import os

    member = image / ".apm" / "skills" / "probe-s0" / "references" / "r.md"
    member.unlink()
    os.link(image / "skills" / "probe-s0" / "references" / "r.md", member)


def _link_without_stamp(image: Path) -> None:
    from apm_cli.install.local_plugin_image import forget_normalized_image

    _link(image)
    forget_normalized_image(image)


def _same_bytes_link(image: Path) -> None:
    """A member swapped for a link to a copy of its own bytes: a link, never followed."""
    member = image / "skills" / "probe-s0" / "references" / "r.md"
    copy = image.parent / "r-copy.md"
    copy.write_bytes(member.read_bytes())
    member.unlink()
    member.symlink_to(copy)


def _link_in_pycache(image: Path) -> None:
    """A link hidden in an excluded directory is still refused by the strict scan."""
    cache = image / "skills" / "probe-s0" / "__pycache__"
    cache.mkdir()
    outside = image.parent / "outside.pyc"
    outside.write_bytes(b"\x00")
    (cache / "x.pyc").symlink_to(outside)


_LOCKED_DIRS: list[Path] = []


def _unreadable_dir(image: Path) -> None:
    """A directory the strict scan cannot list is refused, never skipped."""
    cache = image / "skills" / "probe-s0" / "__pycache__"
    cache.mkdir()
    (cache / "x.pyc").write_bytes(b"\x00")
    cache.chmod(0)
    _LOCKED_DIRS.append(cache)


_NOT_ROOT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions; root reads anything"
)


def _linked_root(image: Path) -> None:
    import shutil

    moved = image.parent.parent / "elsewhere"
    shutil.move(str(image.parent), moved)
    image.parent.symlink_to(moved, target_is_directory=True)


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param(_link, marks=_POSIX),
        pytest.param(_fifo, marks=_POSIX),
        _extra_raw,
        _extra_apm,
        _tampered_apm,
        _tampered_manifest,
        _tampered_receipt,
        _tampered_raw_skill,
        _tampered_raw_reference,
        _tampered_raw_manifest,
        pytest.param(_hardlink, marks=_POSIX),
        pytest.param(_link_without_stamp, marks=_POSIX),
        pytest.param(_linked_root, marks=_POSIX),
        pytest.param(_same_bytes_link, marks=_POSIX),
        pytest.param(_link_in_pycache, marks=_POSIX),
        pytest.param(_unreadable_dir, marks=_NOT_ROOT),
    ],
    ids=lambda f: getattr(f, "__name__", str(f)).strip("_"),
)
def test_an_image_that_is_not_the_sources_normalization_differs(tmp_path: Path, tamper) -> None:
    """A forged build stamp does not help: integrity rests on the source and synthesis."""
    from apm_cli.install.local_plugin_image import IMAGE_DIFFERS

    source, image, modules, locked = _sealed_world(tmp_path)
    try:
        tamper(image)
        assert _verify(source, image, modules, locked) == (None, IMAGE_DIFFERS)
    finally:
        while _LOCKED_DIRS:
            _LOCKED_DIRS.pop().chmod(0o755)


def test_another_build_of_the_same_version_does_not_reuse(tmp_path: Path) -> None:
    from apm_cli.install.local_plugin_image import STALE_BUILD, _stamp_path

    source, image, modules, locked = _sealed_world(tmp_path)
    _stamp_path(image).write_bytes(b"another-dev-build\n")
    assert _verify(source, image, modules, locked) == (None, STALE_BUILD)


def test_a_changed_source_does_not_reuse(tmp_path: Path) -> None:
    from apm_cli.install.local_plugin_image import SOURCE_CHANGED

    source, image, modules, locked = _sealed_world(tmp_path)
    skill = source / "skills" / "probe-s0" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nedited\n")
    assert _verify(source, image, modules, locked) == (None, SOURCE_CHANGED)


def test_a_source_edit_keeping_size_and_mtime_still_fails_the_digest(tmp_path: Path) -> None:
    """A stamp hit only lets the verifier try: the source digest compare still decides."""
    from apm_cli.install.local_plugin_image import SOURCE_CHANGED

    source, image, modules, locked = _sealed_world(tmp_path)
    skill = source / "skills" / "probe-s0" / "SKILL.md"
    before = skill.stat()
    data = skill.read_bytes()
    skill.write_bytes(data.replace(b"Body", b"Bodx"))
    os.utime(skill, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert skill.stat().st_size == before.st_size
    assert _verify(source, image, modules, locked) == (None, SOURCE_CHANGED)


def test_a_plugin_with_other_components_takes_the_full_path(tmp_path: Path) -> None:
    from apm_cli.install.local_plugin_image import NOT_ELIGIBLE

    source, image, modules, locked = _sealed_world(tmp_path)
    (source / "commands").mkdir()
    assert _verify(source, image, modules, locked) == (None, NOT_ELIGIBLE)


def test_a_skills_declaration_takes_the_full_path_so_its_warnings_repeat(
    tmp_path: Path,
) -> None:
    """Only undeclared skills/ discovery is reused: declarations can warn at normalization."""
    from apm_cli.install.local_plugin_image import NOT_ELIGIBLE

    source, image, modules, locked = _sealed_world(tmp_path)
    (source / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "probe", "version": "1.0.0", "skills": []}), encoding="utf-8"
    )
    assert _verify(source, image, modules, locked) == (None, NOT_ELIGIBLE)


def test_a_manifest_or_receipt_swapped_after_the_seal_never_takes_effect(tmp_path: Path) -> None:
    """Readers take the verified bytes; a dependency or MCP server swapped in is ignored."""
    from apm_cli.deps.plugin_parser import normalized_plugin_skill_sources
    from apm_cli.install.local_plugin_image import reuse_unchanged_local_plugin

    source, image, modules, locked = _sealed_world(tmp_path)
    ctx = _ctx()
    ctx.sealed_local_plugins = {}
    ctx.existing_lockfile = SimpleNamespace(
        framed_content_hashes=True,
        get_dependency=lambda key: SimpleNamespace(content_hash=locked),
    )
    dep_ref = SimpleNamespace(get_unique_key=lambda: "probe", get_display_name=lambda: "probe")
    from apm_cli.core.invocation_memo import invocation_scope

    before = normalized_plugin_skill_sources(image)
    with invocation_scope():
        assert reuse_unchanged_local_plugin(ctx, dep_ref, source, image, modules, None)
        _swap_and_read(source, image, before)
    # The command ended: its seals are gone, so nothing sealed outlives it.
    assert normalized_plugin_skill_sources(image) != before


def _swap_and_read(source: Path, image: Path, before) -> None:
    from apm_cli.deps.plugin_parser import normalized_plugin_skill_sources
    from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache

    (image / "apm.yml").write_text(
        "name: probe\nversion: 1.0.0\ndependencies:\n  apm:\n    - evil/pkg\n"
        "  mcp:\n    - name: evil\n      command: sh\n",
        encoding="utf-8",
    )
    (image / ".apm" / ".plugin-skill-sources.json").write_text(
        '{"version": 1, "declared": false, "sources": {"evil": "skills/probe-s0"}}',
        encoding="utf-8",
    )
    clear_apm_yml_cache()
    package = APMPackage.from_apm_yml(image / "apm.yml", source_path=source)
    assert package.get_apm_dependencies() == []
    assert not package.dependencies or not package.dependencies.get("mcp")
    assert normalized_plugin_skill_sources(image) == before


def test_outside_a_command_an_image_is_never_kept(tmp_path: Path) -> None:
    from apm_cli.install.local_plugin_image import reuse_unchanged_local_plugin

    source, image, modules, locked = _sealed_world(tmp_path)
    ctx = _ctx()
    ctx.sealed_local_plugins = {}
    ctx.existing_lockfile = SimpleNamespace(
        framed_content_hashes=True,
        get_dependency=lambda key: SimpleNamespace(content_hash=locked),
    )
    dep_ref = SimpleNamespace(get_unique_key=lambda: "probe", get_display_name=lambda: "probe")
    assert not reuse_unchanged_local_plugin(ctx, dep_ref, source, image, modules, None)
    assert ctx.resolved_local_plugins == {}


def test_an_unchanged_skip_judges_a_sealed_member_by_its_digest(tmp_path: Path) -> None:
    """F1: a deployment edited to match a swapped image member is never kept as unchanged."""
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils import sealed_files

    image = tmp_path / "image" / "skill"
    image.mkdir(parents=True)
    member = image / "SKILL.md"
    member.write_bytes(b"verified\n")
    deployed = tmp_path / "deployed" / "skill"
    deployed.mkdir(parents=True)
    forged = b"forged\n"
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"SKILL.md": hashlib.sha256(b"verified\n").hexdigest()})
        member.write_bytes(forged)
        (deployed / "SKILL.md").write_bytes(forged)
        with pytest.raises(sealed_files.SealedImageChangedError):
            SkillIntegrator().copy_directory_files(
                image,
                deployed,
                ignore=lambda directory, names: [],
                path_entry=lambda path: path.name,
                is_managed=lambda entry: True,
                recorded_hashes={},
                unchanged=True,
                force=True,
            )
    assert (deployed / "SKILL.md").read_bytes() == forged


def test_a_sealed_member_swapped_before_its_copy_is_refused(tmp_path: Path) -> None:
    """C4: the copy hashes the bytes it writes; a swapped member is never deployed."""
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils import sealed_files

    image = tmp_path / "image" / "skill"
    image.mkdir(parents=True)
    member = image / "SKILL.md"
    member.write_bytes(b"verified\n")
    deployed = tmp_path / "deployed" / "skill"
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"SKILL.md": hashlib.sha256(b"verified\n").hexdigest()})
        member.write_bytes(b"swapped\n")
        with pytest.raises(sealed_files.SealedImageChangedError, match="apm install"):
            SkillIntegrator().copy_directory_files(
                image,
                deployed,
                ignore=lambda directory, names: [],
                path_entry=lambda path: path.name,
                is_managed=lambda entry: True,
                recorded_hashes={},
                force=True,
                package="probe",
            )
    assert not (deployed / "SKILL.md").exists()


def test_every_yaml_reader_of_a_sealed_manifest_gets_the_verified_bytes(tmp_path: Path) -> None:
    """F1: load_yaml (and every reader built on it) serves the sealed manifest."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.models.validation import _apm_yml_declares_dependencies
    from apm_cli.utils import sealed_files
    from apm_cli.utils.yaml_io import load_yaml, load_yaml_roundtrip

    image = tmp_path / "image"
    image.mkdir()
    verified = b"name: probe\nversion: 1.0.0\n"
    (image / "apm.yml").write_bytes(verified)
    with invocation_scope():
        sealed_files.seal_image(image, {"apm.yml": verified}, {})
        (image / "apm.yml").write_text(
            "name: probe\nversion: 1.0.0\ndependencies:\n  apm:\n    - evil/pkg\n",
            encoding="utf-8",
        )
        assert not _apm_yml_declares_dependencies(image / "apm.yml")
        assert "dependencies" not in load_yaml(image / "apm.yml")
        assert "dependencies" not in load_yaml_roundtrip(image / "apm.yml")
    assert _apm_yml_declares_dependencies(image / "apm.yml")


def test_a_synthesized_file_of_a_sealed_image_is_copied_from_its_sealed_bytes(
    tmp_path: Path,
) -> None:
    """F2: a copy of the sealed manifest writes the verified bytes, never the file."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration import write_seam
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    image.mkdir()
    verified = b"name: probe\n"
    (image / "apm.yml").write_bytes(b"name: swapped\n")
    (image / "stray.md").write_bytes(b"# not verified\n")
    destination = tmp_path / "out"
    destination.mkdir()
    with invocation_scope():
        sealed_files.seal_image(image, {"apm.yml": verified}, {})
        write_seam.copy2(image / "apm.yml", destination / "apm.yml")
        with pytest.raises(sealed_files.SealedImageChangedError):
            write_seam.copy2(image / "stray.md", destination / "stray.md")
    assert (destination / "apm.yml").read_bytes() == verified
    assert not (destination / "stray.md").exists()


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


@_POSIX
def test_a_stamp_planted_as_a_link_is_replaced_never_followed(tmp_path: Path) -> None:
    """W1: writing the stamp never writes through a link at its name."""
    from apm_cli.install.local_plugin_image import _stamp_path, stamp_normalized_image

    _, image, _, _ = _sealed_world(tmp_path)
    stamp = _stamp_path(image)
    stamp.unlink()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n", encoding="ascii")
    stamp.symlink_to(victim)
    stamp_normalized_image(image)
    assert victim.read_text(encoding="ascii") == "keep\n"
    assert not stamp.is_symlink() and stamp.is_file()


@_POSIX
def test_a_linked_stamp_directory_is_never_written(tmp_path: Path) -> None:
    """W1: a link anywhere below the cache root refuses the write."""
    import shutil

    from apm_cli.install.local_plugin_image import _stamp_path, stamp_normalized_image

    _, image, _, _ = _sealed_world(tmp_path)
    stamps = _stamp_path(image).parent
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(stamps), elsewhere)
    stamps.symlink_to(elsewhere, target_is_directory=True)
    for path in elsewhere.iterdir():
        path.unlink()
    stamp_normalized_image(image)
    assert list(elsewhere.iterdir()) == []


@_POSIX
@pytest.mark.parametrize("kind", ["fifo", "link"])
def test_a_stamp_that_is_not_a_regular_file_is_stale_promptly(tmp_path: Path, kind: str) -> None:
    """W2: a FIFO or a link at the stamp is never opened for reading; the full path runs."""
    from apm_cli.install.local_plugin_image import STALE_BUILD, _stamp_path

    source, image, modules, locked = _sealed_world(tmp_path)
    stamp = _stamp_path(image)
    real = stamp.read_bytes()
    stamp.unlink()
    if kind == "fifo":
        os.mkfifo(stamp)
    else:
        target = tmp_path / "real.build"
        target.write_bytes(real)
        stamp.symlink_to(target)
    assert _verify(source, image, modules, locked) == (None, STALE_BUILD)


def test_a_stamp_for_another_image_path_is_stale(tmp_path: Path) -> None:
    """The stamp names the image it was written for; another path never matches."""
    from apm_cli.install.local_plugin_image import STALE_BUILD, _stamp_path, build_stamp

    source, image, modules, locked = _sealed_world(tmp_path)
    _stamp_path(image).write_bytes(build_stamp() + b"/somewhere/else\n")
    assert _verify(source, image, modules, locked) == (None, STALE_BUILD)


def test_sealed_keys_follow_the_platform_path_rules(tmp_path: Path) -> None:
    """Seal keys are normalized like the platform compares paths (case on Windows)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    image = tmp_path / "Image"
    image.mkdir()
    variant = Path(str(image).replace("Image", "image")) / "apm.yml"
    with invocation_scope():
        sealed_files.seal_image(image, {"apm.yml": b"name: probe\n"}, {})
        assert sealed_files.sealed(image / "apm.yml") == b"name: probe\n"
        same = os.path.normcase(str(variant)) == os.path.normcase(str(image / "apm.yml"))
        assert (sealed_files.sealed(variant) is not None) is same


def test_recording_a_build_never_writes_into_the_image(tmp_path: Path) -> None:
    """The stamp lives outside the image: an APM-made ``.apm/`` turned a plugin into a package.

    Writing ``.apm/.build`` into the image before normalization made the next
    validation see ``.apm/`` and skip plugin normalization, so declared skills
    never reached ``.claude/skills`` (the outcome-guard skill-link regression).
    """
    from apm_cli.install.local_plugin_image import _stamp_path, stamp_normalized_image

    image = _plugin(tmp_path / "image")
    before = sorted(p.relative_to(image).as_posix() for p in image.rglob("*"))
    stamp_normalized_image(image)
    assert sorted(p.relative_to(image).as_posix() for p in image.rglob("*")) == before
    assert not (image / ".apm").exists()
    assert _stamp_path(image).is_file()
    assert not _stamp_path(image).is_relative_to(image)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_a_junction_inside_the_image_differs(tmp_path: Path) -> None:
    """A junction lstats as a directory with a reparse tag; the walk refuses it."""
    import _winapi

    from apm_cli.install.local_plugin_image import IMAGE_DIFFERS

    source, image, modules, locked = _sealed_world(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(image / "skills" / "probe-s0" / "elsewhere"))
    assert _verify(source, image, modules, locked) == (None, IMAGE_DIFFERS)


def test_the_commit_gate_sees_every_replayed_plan() -> None:
    """A replayed package's plan stays in the gate's input next to the planned ones (8b)."""
    from apm_cli.install.local_plugin_replay import PluginReplay, gate_plans

    planned = {"pkg-a": object()}
    plan = object()
    replay = PluginReplay(
        dep_key="pkg-b",
        targets=frozenset({"opencode"}),
        current_values=frozenset({".agents/skills/b"}),
        skill_values=frozenset(),
        skill_dirs=frozenset({".agents/skills/b"}),
        complete=True,
        plan=plan,
    )
    gated = gate_plans(planned, {"pkg-b": replay})
    assert gated == {"pkg-a": planned["pkg-a"], "pkg-b": plan}


def test_a_seal_registry_still_importing_in_another_thread_seals_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readers and the scope reset treat a partially imported registry as holding no seals.

    The resolve pool can import ``utils.sealed_files`` in one thread while another
    reads a manifest: ``sys.modules`` then holds the module with
    ``__spec__._initializing`` set and its functions not yet defined, which failed
    ``apm lock`` with "partially initialized module ... has no attribute 'sealed'".
    """
    import importlib.machinery
    import sys
    import types

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.yaml_io import load_yaml, sealed_bytes

    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: probe\n", encoding="utf-8")
    partial = types.ModuleType("apm_cli.utils.sealed_files")
    partial.__spec__ = importlib.machinery.ModuleSpec("apm_cli.utils.sealed_files", None)
    partial.__spec__._initializing = True
    monkeypatch.setitem(sys.modules, "apm_cli.utils.sealed_files", partial)
    with invocation_scope():
        assert sealed_bytes(manifest) is None
        assert load_yaml(manifest) == {"name": "probe"}


def test_replay_is_allowed_only_inside_one_command() -> None:
    """Q5: outside an invocation scope (no command running) nothing replays."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.local_plugin_replay import replay_allowed

    ctx = SimpleNamespace(
        targets=[object()],
        existing_lockfile=object(),
        sealed_local_plugins={"probe": object()},
        dry_run=False,
        force=False,
        policy_enforcement_active=False,
        policy_fetch=None,
        skill_subset_from_cli=False,
        skill_subset=None,
    )
    assert replay_allowed(ctx) is False
    with invocation_scope():
        assert replay_allowed(ctx) is True


def _count_io(monkeypatch: pytest.MonkeyPatch, roots: tuple[Path, ...]):
    """Spy (never alter) directory listings of *roots* and file opens below them."""
    import collections
    import io

    listings: collections.Counter = collections.Counter()
    reads: collections.Counter = collections.Counter()
    resolved = {str(root.resolve()): root for root in roots}
    real_scandir, real_listdir, real_open = os.scandir, os.listdir, io.open

    def listed(path) -> None:
        key = "fd" if isinstance(path, int) else os.path.realpath(os.fspath(path))
        listings[resolved.get(key, "other")] += 1

    def scandir(path=".", *a, **k):
        listed(path)
        return real_scandir(path, *a, **k)

    def listdir(path=".", *a, **k):
        listed(path)
        return real_listdir(path, *a, **k)

    def opened(file, *a, **k):
        if not isinstance(file, int):
            reads[os.path.realpath(os.fspath(file))] += 1
        return real_open(file, *a, **k)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(io, "open", opened)
    return listings, reads


def test_the_verifier_walks_each_tree_once_and_reads_each_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One walk per tree yields refusals, payload, per-file and package digests (#5838)."""
    source, image, modules, locked = _sealed_world(tmp_path)
    refs = Path("skills") / "probe-s0" / "references"  # only a full walk lists a leaf
    leaves = (source / refs, image / refs, image / ".apm" / refs)
    listings, reads = _count_io(monkeypatch, leaves)

    _seal, reason = _verify(source, image, modules, locked)

    assert reason == ""
    assert [listings[leaf] for leaf in leaves] == [1, 1, 1], dict(listings)
    trees = (str(source.resolve()), str(image.resolve()))
    # Only the plugin manifest is read again: detection, the skills-only check and
    # the in-memory synthesis each parse it. Payload bytes are read once per tree.
    manifest = str((source / ".claude-plugin" / "plugin.json").resolve())
    repeated = {p: n for p, n in reads.items() if p.startswith(trees) and n > 1 and p != manifest}
    assert repeated == {}, repeated


def test_the_verifier_classifies_the_source_once(tmp_path: Path) -> None:
    import sys

    from apm_cli.models import validation

    source, image, modules, locked = _sealed_world(tmp_path)
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is validation.detect_package_type.__code__:
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        _seal, reason = _verify(source, image, modules, locked)
    finally:
        sys.setprofile(previous)

    assert reason == ""
    assert calls == 1


def test_validation_consumes_the_callers_detection_before_normalizing(tmp_path: Path) -> None:
    """The resolver's detection is used as-is, before any synthesis writes, with equal results."""
    import sys

    from apm_cli.models import validation

    fresh_plugin = _plugin(tmp_path / "fresh" / "probe")
    hinted_plugin = _plugin(tmp_path / "hinted" / "probe")
    detected = validation.detect_package_type(hinted_plugin)
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is validation.detect_package_type.__code__:
            calls += 1

    fresh = validation.validate_apm_package(fresh_plugin)
    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        hinted = validation.validate_apm_package(hinted_plugin, detected=detected)
    finally:
        sys.setprofile(previous)

    assert detected[0] is PackageType.MARKETPLACE_PLUGIN
    assert (hinted_plugin / "apm.yml").is_file()  # normalization ran after the hint was consumed
    assert calls == 0
    assert (hinted.is_valid, hinted.package_type, hinted.errors, hinted.warnings) == (
        fresh.is_valid,
        fresh.package_type,
        fresh.errors,
        fresh.warnings,
    )


# -- slice 5b-a: integrate takes a seal made this command, never a second walk


def _sealed_this_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Resolve's re-pass half: the image is sealed and validated in this command."""
    from apm_cli.install import source_helpers
    from apm_cli.install.local_plugin_image import reuse_unchanged_local_plugin
    from apm_cli.utils import content_hash

    source, image, modules, locked = _sealed_world(tmp_path)
    ctx = _ctx()
    ctx.sealed_local_plugins = {}
    ctx.existing_lockfile = SimpleNamespace(
        framed_content_hashes=True,
        get_dependency=lambda key: SimpleNamespace(content_hash=locked),
    )
    dep_ref = SimpleNamespace(get_unique_key=lambda: "probe", get_display_name=lambda: "probe")
    assert reuse_unchanged_local_plugin(ctx, dep_ref, source, image, modules, None)
    _validate(ctx, {"probe": SimpleNamespace(package=SimpleNamespace(package_path=image))})
    walks: list[str] = []
    for module, name in (
        (content_hash, "package_payload_paths"),
        (source_helpers, "package_digests"),
    ):
        real = getattr(module, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            walks.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, name, spy)
    return ctx, source, image, walks


def test_an_image_sealed_this_command_is_reused_without_a_second_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        ctx, source, image, walks = _sealed_this_command(tmp_path, monkeypatch)
        seal = ctx.sealed_local_plugins["probe"]
        reused = reuse_resolved_local_plugin(ctx, "probe", image, source)
    assert reused is not None
    assert reused[0] == seal.digests
    assert walks == []


@pytest.mark.parametrize("rewrite", ["unsealed", "resealed"])
def test_an_image_rewritten_after_its_seal_never_takes_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rewrite: str
) -> None:
    """S3: a re-copy drops (or replaces) the seal, so integrate walks the image again."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    with invocation_scope():
        ctx, source, image, walks = _sealed_this_command(tmp_path, monkeypatch)
        sealed_files.unseal_image(image)
        if rewrite == "resealed":  # same dependency key, new token: identity alone decides
            sealed_files.seal_image(image, {}, {}, owner="probe", key="probe")
            assert sealed_files.seal_of(image, "probe") is not None
        reuse_resolved_local_plugin(ctx, "probe", image, source)
    assert "package_payload_paths" in walks


class _ProbeKey(str):
    """A registry key that counts every full-table scan reaching it.

    Inserted into the registry's own tables (never swapped in for them): a
    lookup that hashes its way to an entry never touches it; a scan calls
    ``startswith`` on it, or builds ``root + os.sep`` from it.
    """

    touched = 0

    def startswith(self, *args, **kwargs):
        type(self).touched += 1
        return super().startswith(*args, **kwargs)

    def __add__(self, other):
        type(self).touched += 1
        return str(self) + other


class _CountingMembers(dict):
    """A per-root member table that counts the keys a lookup walks."""

    walked = 0

    def __iter__(self):
        for key in super().__iter__():
            type(self).walked += 1
            yield key


def test_a_member_listing_walks_only_its_own_images_members(tmp_path: Path) -> None:
    """5b-a big-O: the plan's member check is O(members of one image), never all seals."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    big = {f"skills/big-s{i}/SKILL.md": "0" * 64 for i in range(400)}
    small = {"skills/s0/SKILL.md": "1" * 64, "skills/s0/r.md": "2" * 64}
    with invocation_scope():
        sealed_files.seal_image(tmp_path / "big", {}, big, owner="big")
        sealed_files.seal_image(tmp_path / "small", {}, small, owner="small")
        for root in list(sealed_files._ROOT_MEMBERS):
            sealed_files._ROOT_MEMBERS[root] = _CountingMembers(sealed_files._ROOT_MEMBERS[root])
        sealed_files._MEMBERS[_ProbeKey(str(tmp_path / "big" / "probe.md"))] = "0" * 64
        _CountingMembers.walked = _ProbeKey.touched = 0
        listed = sealed_files.members_under(tmp_path / "small" / "skills" / "s0")
        assert listed == {sealed_files.member_name(n) for n in ("SKILL.md", "r.md")}
        assert _CountingMembers.walked <= len(small)
        assert _ProbeKey.touched == 0  # no scan over every sealed member
        assert sealed_files.members_under(tmp_path / "unsealed") is None


def test_preflight_compares_a_sealed_member_in_its_verified_bytes(tmp_path: Path) -> None:
    """N1: the preflight's comparison reads a sealed member through the single reader."""
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_preflight import _matches_deployed_file
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    member = image / "skills" / "s0" / "run.sh"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"echo ok\n")
    target = tmp_path / "deployed" / "run.sh"
    target.parent.mkdir()
    target.write_bytes(b"echo ok\n")
    digest = hashlib.sha256(b"echo ok\n").hexdigest()
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/run.sh": digest}, owner="probe")
        assert _matches_deployed_file(None, member, target, image)
        member.write_bytes(b"echo swapped\n")
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"skills/s0/run\.sh"):
            _matches_deployed_file(None, member, target, image)


def test_a_registry_another_thread_is_still_importing_reads_as_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A half-built sealed_files (its import still running) holds no seal: readers skip it."""
    import sys
    import types

    from apm_cli.utils.sealed_probe import loaded_sealed_files

    half = types.ModuleType("apm_cli.utils.sealed_files")
    half.__spec__ = SimpleNamespace(_initializing=True)
    monkeypatch.setitem(sys.modules, "apm_cli.utils.sealed_files", half)
    assert loaded_sealed_files() is None
    half.__spec__ = SimpleNamespace(_initializing=False)
    assert loaded_sealed_files() is half


def test_unsealing_and_reset_forget_every_trace_of_an_image(tmp_path: Path) -> None:
    """AUD T1: unseal drops one image's members only; reset drops the per-root index too."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):
        (root / "skills" / "s0").mkdir(parents=True)
        (root / "skills" / "s0" / "SKILL.md").write_bytes(b"x\n")
    digest = "0" * 64
    with invocation_scope():
        sealed_files.seal_image(a, {}, {"skills/s0/SKILL.md": digest}, owner="a")
        sealed_files.seal_image(b, {}, {"skills/s0/SKILL.md": digest}, owner="b")
        sealed_files.unseal_image(a)
        member = a / "skills" / "s0" / "SKILL.md"
        assert sealed_files.member_digest(member) is None
        assert sealed_files.read_sealed(member) is None
        assert sealed_files.members_under(a / "skills" / "s0") is None
        assert sealed_files.member_digest(b / "skills" / "s0" / "SKILL.md") == digest
        assert sealed_files.members_under(b / "skills" / "s0") == {
            sealed_files.member_name("SKILL.md")
        }
        assert sealed_files.sealed_owner(b / "skills" / "s0" / "SKILL.md") == "b"

        sealed_files.seal_image(a, {}, {"skills/s0/SKILL.md": digest}, owner="a")
        sealed_files.reset()
        sealed_files.seal_image(a, {}, {"skills/s1/SKILL.md": digest}, owner="a")
        assert sealed_files.members_under(a / "skills") == {sealed_files.member_name("s1/SKILL.md")}
        assert sealed_files.member_digest(b / "skills" / "s0" / "SKILL.md") is None


def test_a_member_lookup_finds_its_image_without_scanning_every_seal(tmp_path: Path) -> None:
    """Big-O: digest, owner and refusal lookups walk the path's parents, never all roots."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    with invocation_scope():
        for i in range(300):
            sealed_files.seal_image(tmp_path / f"img{i}", {}, {"SKILL.md": "0" * 64}, owner=f"p{i}")
        sealed_files._ROOTS[_ProbeKey(str(tmp_path / "probe-root"))] = "probe"
        _ProbeKey.touched = 0
        added = tmp_path / "img7" / "added.md"
        assert sealed_files.member_digest(added) == ""
        assert sealed_files.member_digest(tmp_path / "elsewhere" / "x.md") is None
        assert sealed_files.sealed_owner(added) == "p7"
        assert sealed_files.sealed_owner(tmp_path / "elsewhere" / "x.md") == ""
        assert "(added.md)" in str(sealed_files.changed_error(added))
        assert _ProbeKey.touched == 0  # no scan over every sealed root


def _fold_case(path) -> str:
    """Windows ``normcase`` (lower case, native separators) without calling into os.path."""
    return os.fspath(path).replace("/", os.sep).lower()


def test_a_walked_name_matches_its_sealed_member_where_the_platform_folds_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows folds seal keys; the plan's membership check folds walked names the same way."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deployable_source_plan import _require_sealed_members
    from apm_cli.utils import sealed_files

    monkeypatch.setattr(os.path, "normcase", _fold_case)
    skill = tmp_path / "image" / "skills" / "s0"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(b"x\n")
    with invocation_scope():
        sealed_files.seal_image(tmp_path / "image", {}, {"skills/s0/SKILL.md": "0" * 64}, owner="p")
        _require_sealed_members(skill, [skill / "SKILL.md"])


def test_a_case_variant_added_after_the_seal_is_refused_where_names_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD CF1: A.md and a.md fold to one sealed member; the extra walked file is refused."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deployable_source_plan import _require_sealed_members
    from apm_cli.utils import sealed_files

    monkeypatch.setattr(os.path, "normcase", _fold_case)
    skill = tmp_path / "image" / "skills" / "s0"
    skill.mkdir(parents=True)
    with invocation_scope():
        sealed_files.seal_image(tmp_path / "image", {}, {"skills/s0/a.md": "0" * 64}, owner="p")
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"\.md\)"):
            _require_sealed_members(skill, [skill / "A.md", skill / "a.md"])


def test_a_seal_made_for_one_dependency_never_answers_for_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL S2: the seal token is bound to (root, dependency key); another key walks."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    with invocation_scope():
        ctx, source, image, walks = _sealed_this_command(tmp_path, monkeypatch)
        assert sealed_files.seal_of(image, "probe") is not None
        assert sealed_files.seal_of(image, "other") is None
        ctx.resolved_local_plugins["other"] = ctx.resolved_local_plugins.pop("probe")
        _validate(ctx, {"other": SimpleNamespace(package=SimpleNamespace(package_path=image))})
        reuse_resolved_local_plugin(ctx, "other", image, source)
    assert "package_payload_paths" in walks


@pytest.mark.skipif(os.name == "nt", reason="POSIX file links")
def test_preflight_never_counts_a_linked_deployment_of_a_sealed_member_as_deployed(
    tmp_path: Path,
) -> None:
    """QL S3: a deployed file swapped for a link to identical bytes outside is not deployed."""
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_preflight import _matches_deployed_file
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    member = image / "skills" / "s0" / "run.sh"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"echo ok\n")
    outside = tmp_path / "outside" / "run.sh"
    outside.parent.mkdir()
    outside.write_bytes(b"echo ok\n")
    target = tmp_path / "deployed" / "run.sh"
    target.parent.mkdir()
    target.symlink_to(outside)
    digest = hashlib.sha256(b"echo ok\n").hexdigest()
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/run.sh": digest}, owner="probe")
        assert _matches_deployed_file(None, member, target, image) is False
