"""req-lk-012 / req-lk-016 (0.1.82): a committed Git LFS pointer hashes as itself.

A consumer that replaces a committed LFS pointer with the object it names
records the same ``content_hash`` and deployed-file hash as a consumer that
left the pointer in place, so either lock re-verifies on the other (#5828).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import (
    LFS_SIDECAR,
    canonical_lfs_pointer,
    compute_file_hash,
    compute_package_hash,
    load_lfs_objects,
    reset_lfs_objects,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-lk-012", "req-lk-016")]

_OBJECT = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
_OID = hashlib.sha256(_OBJECT).hexdigest()
_POINTER = canonical_lfs_pointer(_OID, len(_OBJECT))


@pytest.fixture(autouse=True)
def _no_registered_objects():
    reset_lfs_objects()
    yield
    reset_lfs_objects()


def _twins(root: Path) -> tuple[Path, Path]:
    """The same committed package: one left as its pointer, one hydrated."""
    pointer_pkg, hydrated_pkg = root / "pointer", root / "hydrated"
    for pkg, asset in ((pointer_pkg, _POINTER), (hydrated_pkg, _OBJECT)):
        (pkg / "assets").mkdir(parents=True)
        (pkg / "SKILL.md").write_bytes(b"# Skill\n")
        (pkg / "assets" / "logo.png").write_bytes(asset)
    sidecar = {"objects": {"assets/logo.png": {"oid": _OID, "size": len(_OBJECT)}}}
    (hydrated_pkg / LFS_SIDECAR).write_text(json.dumps(sidecar), encoding="utf-8")
    return pointer_pkg, hydrated_pkg


@pytest.mark.req("req-lk-016")
@pytest.mark.parametrize("framed", [True, False], ids=["version-4-stream", "legacy-stream"])
def test_a_hydrated_lfs_file_contributes_its_committed_pointer_to_content_hash(
    tmp_path: Path, framed: bool
) -> None:
    pointer_pkg, hydrated_pkg = _twins(tmp_path)
    plain = tmp_path / "plain"
    (plain / "assets").mkdir(parents=True)
    (plain / "SKILL.md").write_bytes(b"# Skill\n")
    (plain / "assets" / "logo.png").write_bytes(_OBJECT)

    pointer_hash = compute_package_hash(pointer_pkg, framed=framed)
    assert compute_package_hash(hydrated_pkg, framed=framed) == pointer_hash
    # Without the pointer record the same bytes are an ordinary file, hashed raw.
    assert compute_package_hash(plain, framed=framed) != pointer_hash


@pytest.mark.req("req-lk-012")
def test_a_deployed_hydrated_lfs_file_hashes_as_its_committed_pointer(tmp_path: Path) -> None:
    pointer_pkg, hydrated_pkg = _twins(tmp_path)
    pointer_hash = compute_file_hash(pointer_pkg / "assets" / "logo.png")
    raw_hash = compute_file_hash(hydrated_pkg / "assets" / "logo.png")
    assert raw_hash == f"sha256:{_OID}"  # an unrelated file of these bytes stays raw

    load_lfs_objects([hydrated_pkg])
    assert compute_file_hash(hydrated_pkg / "assets" / "logo.png") == pointer_hash
    assert compute_file_hash(pointer_pkg / "assets" / "logo.png") == pointer_hash
    assert compute_file_hash(hydrated_pkg / "SKILL.md") == compute_file_hash(
        pointer_pkg / "SKILL.md"
    )
