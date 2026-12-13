"""A local plugin image is written from one strict read of its source (#5838 L1 car 1)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.local_image_build import build_image_from_source
from apm_cli.install.local_plugin_image import record_resolved_local_plugin
from apm_cli.install.phases.local_content import (
    _copy_tree_dereferencing_validated,
    materialize_local_package,
)
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.content_hash import compute_package_digests

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name == "nt", reason="Windows keeps the dereferencing copy"),
]


@pytest.fixture(autouse=True)
def _private_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "apm-cache"))


def _plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "probe", "version": "1.0.0"}), encoding="utf-8"
    )
    skill = root / "skills" / "probe-s0"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: probe-s0\ndescription: d \u2014 x\n---\nBody\n", encoding="utf-8"
    )
    (skill / "references" / "ref0.md").write_bytes(b"# Ref\r\n\xe2\x80\x94 crlf kept\r\n")
    tool = skill / "run.sh"
    tool.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    tool.chmod(0o755)
    readonly = skill / "readonly.md"
    readonly.write_text("ro\n", encoding="utf-8")
    readonly.chmod(0o444)
    os.utime(skill / "SKILL.md", ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789))
    return root


def _tree(root: Path) -> dict[str, tuple[int, int, bytes | None]]:
    out = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        data = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
        mtime = info.st_mtime_ns if stat.S_ISREG(info.st_mode) else 0
        out[path.relative_to(root).as_posix()] = (stat.S_IMODE(info.st_mode), mtime, data)
    return out


def test_one_read_image_equals_the_dereferencing_copy(tmp_path: Path) -> None:
    source = _plugin(tmp_path / "src" / "probe")
    copied = tmp_path / "copy" / "probe"
    _copy_tree_dereferencing_validated(source, copied, source)
    built = tmp_path / "built" / "probe"
    built.parent.mkdir()

    assert build_image_from_source(source, built) is True
    assert _tree(built) == _tree(copied)
    assert (built / "skills" / "probe-s0" / "readonly.md").stat().st_mode & stat.S_IWUSR


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        existing_lockfile=None,
        update_refs=True,
        local_copy_digests={},
        resolved_local_plugins={},
    )


def test_resolve_records_the_digests_of_the_bytes_written(tmp_path: Path) -> None:
    source = _plugin(tmp_path / "src" / "probe")
    expected = compute_package_digests(source, legacy=False)
    image = tmp_path / "apm_modules" / "_local" / "probe"
    ref = DependencyReference.parse(str(source))
    with invocation_scope():
        materialize_local_package(ref, image, source.parent)
        # A byte changed after the write is not in the record: resolve never
        # re-reads the copy, and reuse re-proves it against the record.
        (image / "skills" / "probe-s0" / "SKILL.md").write_text("changed\n", encoding="utf-8")
        ctx = _ctx()
        record_resolved_local_plugin(ctx, "_local/probe", ref, image, image)

    assert ctx.resolved_local_plugins["_local/probe"].digests == expected
    assert ctx.local_copy_digests["_local/probe"] == expected
    assert compute_package_digests(image, legacy=False) != expected


def _link(source: Path) -> None:
    (source / "skills" / "probe-s0" / "alias.md").symlink_to("SKILL.md")


def _git(source: Path) -> None:
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def _hardlink(source: Path) -> None:
    os.link(source / "skills" / "probe-s0" / "SKILL.md", source / "twin.md")


@pytest.mark.parametrize("shape", [_link, _git, _hardlink])
def test_a_source_one_read_cannot_model_keeps_the_dereferencing_copy(tmp_path: Path, shape) -> None:
    source = _plugin(tmp_path / "src" / "probe")
    shape(source)
    copied = tmp_path / "copy" / "probe"
    _copy_tree_dereferencing_validated(source, copied, source)
    image = tmp_path / "apm_modules" / "_local" / "probe"
    ref = DependencyReference.parse(str(source))
    with invocation_scope():
        materialize_local_package(ref, image, source.parent)
        ctx = _ctx()
        record_resolved_local_plugin(ctx, "_local/probe", ref, image, image)

    assert _tree(image) == _tree(copied)
    assert ctx.local_copy_digests["_local/probe"] == compute_package_digests(copied, legacy=False)


def _named(root: Path, name: str | None) -> None:
    meta = {"version": "1.0.0"} | ({"name": name} if name else {})
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(meta), encoding="utf-8")


def _fresh_record(tmp_path: Path, source: Path, *, occupied: bool = False):
    from apm_cli.utils import sealed_files

    staged = tmp_path / "staging" / "slot0123"
    destination = tmp_path / "apm_modules" / "_local" / "probe"
    if occupied:
        destination.mkdir(parents=True)
    ref = DependencyReference.parse(str(source))
    materialize_local_package(ref, staged, source.parent)
    ctx = _ctx()
    record_resolved_local_plugin(ctx, "_local/probe", ref, staged, destination)
    record = ctx.resolved_local_plugins["_local/probe"]
    return record, destination, sealed_files


def test_a_new_image_is_served_from_the_bytes_its_source_read(tmp_path: Path) -> None:
    source = _plugin(tmp_path / "src" / "probe")
    raw = (source / "skills" / "probe-s0" / "SKILL.md").read_bytes()
    with invocation_scope():
        record, destination, sealed_files = _fresh_record(tmp_path, source)
        member = destination / ".apm" / "skills" / "probe-s0" / "SKILL.md"
        member.parent.mkdir(parents=True)
        # Whatever lands on disk later, every reader takes the bytes read once.
        member.write_bytes(raw + b"tampered\n")
        served = sealed_files.read_sealed(member)
        unbound = destination / ".apm" / "skills" / "probe-s0" / "extra.md"
        unbound.write_bytes(b"added after the seal\n")
        with pytest.raises(sealed_files.SealedImageChangedError):
            sealed_files.read_sealed(unbound)

    assert record.seal is not None
    assert served == raw


@pytest.mark.parametrize("occupied, name", [(True, "probe"), (False, None)])
def test_an_occupied_destination_or_an_unnamed_manifest_is_not_sealed(
    tmp_path: Path, occupied: bool, name: str | None
) -> None:
    source = _plugin(tmp_path / "src" / "probe")
    _named(source, name)
    with invocation_scope():
        record, destination, sealed_files = _fresh_record(tmp_path, source, occupied=occupied)
        sealed = sealed_files.seal_of(destination, "_local/probe")

    assert record.seal is None
    assert sealed is None
