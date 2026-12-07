"""#5828 C2/L8: a hydrated LFS file hashes in its canonical pointer form."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from apm_cli.utils import content_hash
from apm_cli.utils.content_hash import (
    LFS_SIDECAR,
    canonical_digest,
    canonical_lfs_pointer,
    compute_package_hash,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-package-content-hash")]

_CONTENT = b"\x00binary deck\x01" * 50
_OID = hashlib.sha256(_CONTENT).hexdigest()


def _package(root: Path, asset: bytes, sidecar: dict | None) -> Path:
    (root / "assets").mkdir(parents=True)
    (root / "SKILL.md").write_bytes(b"# Deck\n")
    (root / "assets" / "deck.pptx").write_bytes(asset)
    if sidecar is not None:
        (root / LFS_SIDECAR).write_text(json.dumps({"objects": sidecar}), encoding="utf-8")
    return root


@pytest.mark.parametrize("framed", (True, False), ids=("framed", "legacy"))
def test_hydrated_and_pointer_packages_hash_the_same(tmp_path: Path, framed: bool) -> None:
    entry = {"assets/deck.pptx": {"oid": _OID, "size": len(_CONTENT)}}
    hydrated = _package(tmp_path / "with-lfs", _CONTENT, entry)
    pointer = _package(tmp_path / "without-lfs", canonical_lfs_pointer(_OID, len(_CONTENT)), None)

    assert compute_package_hash(hydrated, framed=framed) == compute_package_hash(
        pointer, framed=framed
    )


@pytest.mark.parametrize(
    "entry",
    (
        {"oid": "f" * 64, "size": len(_CONTENT)},
        {"oid": _OID, "size": len(_CONTENT) + 1},
        {"oid": _OID.upper(), "size": len(_CONTENT)},
        {"oid": _OID, "size": "12"},
    ),
    ids=("wrong-oid", "wrong-size", "non-canonical-oid", "string-size"),
)
def test_forged_sidecar_entry_hashes_the_raw_bytes(tmp_path: Path, entry: dict) -> None:
    forged = _package(tmp_path / "forged", _CONTENT, {"assets/deck.pptx": entry})
    plain = _package(tmp_path / "plain", _CONTENT, None)

    assert compute_package_hash(forged) == compute_package_hash(plain)


def test_sidecar_listing_a_plain_file_hashes_it_raw(tmp_path: Path) -> None:
    entry = {"SKILL.md": {"oid": _OID, "size": len(_CONTENT)}}
    listed = _package(tmp_path / "listed", _CONTENT, entry)
    plain = _package(tmp_path / "plain", _CONTENT, None)

    assert compute_package_hash(listed) == compute_package_hash(plain)


def test_registered_object_digests_in_pointer_form() -> None:
    saved = dict(content_hash._LFS_OBJECTS)
    content_hash._LFS_OBJECTS.clear()
    try:
        pointer = canonical_lfs_pointer(_OID, len(_CONTENT))
        raw_before = canonical_digest(_CONTENT)

        content_hash.register_lfs_objects({_OID: len(_CONTENT)})

        assert canonical_digest(_CONTENT) == canonical_digest(pointer) != raw_before
        edited = _CONTENT + b"edit"
        assert canonical_digest(edited) == hashlib.sha256(edited).hexdigest()
    finally:
        content_hash._LFS_OBJECTS.clear()
        content_hash._LFS_OBJECTS.update(saved)


def test_registered_objects_last_one_invocation() -> None:
    """A long-lived process never carries a hydrated object into the next command."""
    from apm_cli.core.invocation_memo import invocation_scope

    pointer_digest = canonical_digest(canonical_lfs_pointer(_OID, len(_CONTENT)))
    with invocation_scope():
        content_hash.register_lfs_objects({_OID: len(_CONTENT)})
        assert canonical_digest(_CONTENT) == pointer_digest
    assert canonical_digest(_CONTENT) == hashlib.sha256(_CONTENT).hexdigest()
    content_hash.register_lfs_objects({_OID: len(_CONTENT)})
    with invocation_scope():
        assert canonical_digest(_CONTENT) == hashlib.sha256(_CONTENT).hexdigest()


def _modules_world(root: Path, count: int, lfs_package: int | None = None) -> list[dict]:
    rows = []
    for index in range(count):
        package = root / "apm_modules" / "acme" / f"pkg-{index}"
        (package / "skills").mkdir(parents=True)
        for name in range(25):
            (package / "skills" / f"f{name}.md").write_text("x", encoding="ascii")
        if index == lfs_package:
            (package / LFS_SIDECAR).write_text(
                json.dumps({"objects": {"a.bin": {"oid": _OID, "size": len(_CONTENT)}}}),
                encoding="utf-8",
            )
        rows.append({"repo_url": f"acme/pkg-{index}", "resolved_commit": "a" * 40})
    return rows


def test_sidecar_loading_is_o_deps_and_once_per_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1: no tree walk; one open per dependency; a second call in the invocation is free."""
    import os

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.content_hash import load_locked_lfs_objects

    rows = _modules_world(tmp_path, 50)
    calls = {"scandir": 0, "open": 0}
    real_scandir, real_open = os.scandir, os.open

    def scandir(*args, **kwargs):
        calls["scandir"] += 1
        return real_scandir(*args, **kwargs)

    def counted_open(*args, **kwargs):
        calls["open"] += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "open", counted_open)
    with invocation_scope():
        load_locked_lfs_objects(tmp_path, rows)
        first = dict(calls)
        load_locked_lfs_objects(tmp_path, rows)
        second = {key: calls[key] - first[key] for key in calls}

    assert first == {"scandir": 0, "open": 50}, first
    assert second == {"scandir": 0, "open": 0}, second


def test_locked_sidecar_registers_its_objects(tmp_path: Path) -> None:
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.content_hash import load_locked_lfs_objects

    rows = _modules_world(tmp_path, 3, lfs_package=1)
    with invocation_scope():
        load_locked_lfs_objects(tmp_path, rows)
        assert canonical_digest(_CONTENT) == canonical_digest(
            canonical_lfs_pointer(_OID, len(_CONTENT))
        )


@pytest.mark.parametrize("shape", ("symlink", "oversized"))
def test_unsafe_sidecar_reads_as_empty(tmp_path: Path, shape: str) -> None:
    """H1: a linked or oversized sidecar is refused, so every file hashes raw."""
    entry = {"assets/deck.pptx": {"oid": _OID, "size": len(_CONTENT)}}
    package = _package(tmp_path / "pkg", _CONTENT, None)
    real = tmp_path / "real-sidecar.json"
    if shape == "symlink":
        real.write_text(json.dumps({"objects": entry}), encoding="utf-8")
        (package / LFS_SIDECAR).symlink_to(real)
    else:
        padding = " " * (1024 * 1024)
        (package / LFS_SIDECAR).write_text(json.dumps({"objects": entry}) + padding)
    plain = _package(tmp_path / "plain", _CONTENT, None)

    assert content_hash.read_lfs_sidecar(package) == {}
    assert compute_package_hash(package) == compute_package_hash(plain)
