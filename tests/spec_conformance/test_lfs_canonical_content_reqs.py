"""req-lk-012 / req-lk-016 (0.1.82): a committed Git LFS pointer hashes as itself.

A consumer that replaces a committed LFS pointer with the object it names
records the same ``content_hash`` and deployed-file hash as a consumer that
left the pointer in place, so either lock re-verifies on the other. Any
other bytes at that path hash as they are, so an edit is never hidden (#5828).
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
    load_locked_lfs_objects,
    reset_lfs_objects,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-lk-012", "req-lk-016")]

_OBJECT = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
_OID = hashlib.sha256(_OBJECT).hexdigest()
_POINTER = canonical_lfs_pointer(_OID, len(_OBJECT))
_EDITED = _OBJECT[:-1] + b"\x00"  # same size, other bytes
_DEPLOYED = ".github/skills/brand/assets/logo.png"


@pytest.fixture(autouse=True)
def _no_bindings():
    reset_lfs_objects()
    yield
    reset_lfs_objects()


def _package(root: Path, asset: bytes, record: dict | None) -> Path:
    (root / "assets").mkdir(parents=True)
    (root / "SKILL.md").write_bytes(b"# Skill\n")
    (root / "assets" / "logo.png").write_bytes(asset)
    if record is not None:
        (root / LFS_SIDECAR).write_text(json.dumps({"objects": record}), encoding="utf-8")
    return root


def _record(oid: str = _OID, size: int = len(_OBJECT)) -> dict:
    return {"assets/logo.png": {"oid": oid, "size": size}}


def _framed(*entries: tuple[bytes, bytes]) -> str:
    stream = b"".join(path + b"\x00" + hashlib.sha256(data).digest() for path, data in entries)
    return f"sha256:{hashlib.sha256(stream).hexdigest()}"


def _deployed_world(root: Path, asset: bytes, record: dict) -> Path:
    """One locked dependency with an LFS record, and its asset deployed unchanged."""
    _package(root / "apm_modules" / "acme" / "brand", _OBJECT, record)
    deployed = root / _DEPLOYED
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(asset)
    row = {"repo_url": "acme/brand", "resolved_commit": "a" * 40, "deployed_files": [_DEPLOYED]}
    load_locked_lfs_objects(root, [row])
    return deployed


@pytest.mark.req("req-lk-012")
def test_the_canonical_pointer_is_the_pinned_three_line_form() -> None:
    pinned = b"version https://git-lfs.github.com/spec/v1\n" + (
        f"oid sha256:{_OID}\nsize {len(_OBJECT)}\n".encode("ascii")
    )
    assert canonical_lfs_pointer(_OID, len(_OBJECT)) == pinned


@pytest.mark.req("req-lk-016")
def test_a_replaced_lfs_file_contributes_its_pointer_digest_to_the_version_4_stream(
    tmp_path: Path,
) -> None:
    pointer_pkg = _package(tmp_path / "pointer", _POINTER, None)
    hydrated_pkg = _package(tmp_path / "hydrated", _OBJECT, _record())
    plain = _package(tmp_path / "plain", _OBJECT, None)

    expected = _framed((b"SKILL.md", b"# Skill\n"), (b"assets/logo.png", _POINTER))
    assert compute_package_hash(pointer_pkg, framed=True) == expected
    assert compute_package_hash(hydrated_pkg, framed=True) == expected
    # Without the pointer record the same bytes are an ordinary file, hashed raw.
    assert compute_package_hash(plain, framed=True) == _framed(
        (b"SKILL.md", b"# Skill\n"), (b"assets/logo.png", _OBJECT)
    )


@pytest.mark.req("req-lk-016")
@pytest.mark.parametrize(
    ("asset", "record"),
    [
        pytest.param(_EDITED, _record(), id="edited-bytes-under-an-unchanged-record"),
        pytest.param(
            _EDITED,
            _record(hashlib.sha256(_EDITED).hexdigest(), len(_EDITED)),
            id="record-forged-to-the-edited-bytes",
        ),
    ],
)
def test_other_bytes_at_a_replaced_path_never_hash_as_the_pointer(
    tmp_path: Path, asset: bytes, record: dict
) -> None:
    pointer_hash = compute_package_hash(_package(tmp_path / "pointer", _POINTER, None))
    edited_pkg = _package(tmp_path / "edited", asset, record)

    assert compute_package_hash(edited_pkg) != pointer_hash
    if record == _record():
        assert compute_package_hash(edited_pkg) == _framed(
            (b"SKILL.md", b"# Skill\n"), (b"assets/logo.png", asset)
        )


@pytest.mark.req("req-lk-012")
def test_a_deployed_replaced_lfs_file_hashes_as_its_pointer(tmp_path: Path) -> None:
    pointer_file = tmp_path / "pointer" / "logo.png"
    pointer_file.parent.mkdir()
    pointer_file.write_bytes(_POINTER)
    pointer_hash = f"sha256:{hashlib.sha256(_POINTER).hexdigest()}"
    assert compute_file_hash(pointer_file) == pointer_hash

    deployed = _deployed_world(tmp_path / "world", _OBJECT, _record())
    assert compute_file_hash(deployed) == pointer_hash


@pytest.mark.req("req-lk-012")
@pytest.mark.parametrize(
    "record",
    [
        pytest.param(_record(), id="edited-bytes-under-an-unchanged-record"),
        pytest.param(
            _record(hashlib.sha256(_EDITED).hexdigest(), len(_EDITED)),
            id="record-forged-to-the-edited-bytes",
        ),
    ],
)
def test_an_edited_deployed_lfs_file_hashes_its_own_bytes(tmp_path: Path, record: dict) -> None:
    deployed = _deployed_world(tmp_path, _EDITED, record)
    pointer_hash = f"sha256:{hashlib.sha256(_POINTER).hexdigest()}"

    assert compute_file_hash(deployed) != pointer_hash
    if record == _record():
        assert compute_file_hash(deployed) == f"sha256:{hashlib.sha256(_EDITED).hexdigest()}"


@pytest.mark.req("req-lk-012")
def test_replaced_files_that_share_a_path_suffix_each_hash_as_their_own_pointer(
    tmp_path: Path,
) -> None:
    """Two skills each ship a different assets/logo.png; both deployed copies verify."""
    other = b"GIF89a" + bytes(range(255, -1, -1)) * 3
    package = tmp_path / "apm_modules" / "acme" / "brand"
    deployed: dict[str, bytes] = {}
    record: dict[str, dict] = {}
    for skill, data in (("a", _OBJECT), ("b", other)):
        source = package / "skills" / skill / "assets" / "logo.png"
        source.parent.mkdir(parents=True)
        source.write_bytes(data)
        record[f"skills/{skill}/assets/logo.png"] = {
            "oid": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
        target = tmp_path / ".github" / "skills" / skill / "assets" / "logo.png"
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        deployed[f".github/skills/{skill}/assets/logo.png"] = data
    (package / LFS_SIDECAR).write_text(json.dumps({"objects": record}), encoding="utf-8")
    row = {"repo_url": "acme/brand", "resolved_commit": "a" * 40, "deployed_files": [*deployed]}
    load_locked_lfs_objects(tmp_path, [row])

    for rel, data in deployed.items():
        pointer = canonical_lfs_pointer(hashlib.sha256(data).hexdigest(), len(data))
        assert compute_file_hash(tmp_path / rel) == f"sha256:{hashlib.sha256(pointer).hexdigest()}"
