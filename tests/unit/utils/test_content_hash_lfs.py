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


def test_a_bound_deployed_path_digests_in_pointer_form(tmp_path: Path) -> None:
    deployed = tmp_path / ".github" / "skills" / "deck" / "assets" / "deck.pptx"
    pointer = canonical_lfs_pointer(_OID, len(_CONTENT))
    raw_before = canonical_digest(_CONTENT, deployed)
    with _scope():
        content_hash.register_deployed_lfs(
            tmp_path,
            [".github/skills/deck/assets/deck.pptx"],
            {"skills/deck/assets/deck.pptx": (_OID, len(_CONTENT))},
        )
        assert canonical_digest(_CONTENT, deployed) == canonical_digest(pointer) != raw_before
        edited = _CONTENT + b"edit"
        assert canonical_digest(edited, deployed) == hashlib.sha256(edited).hexdigest()


def test_bindings_last_one_invocation(tmp_path: Path) -> None:
    """A long-lived process never carries a hydrated binding into the next command."""
    deployed = tmp_path / "a.bin"
    pointer_digest = canonical_digest(canonical_lfs_pointer(_OID, len(_CONTENT)))
    with _scope():
        content_hash.register_deployed_lfs(tmp_path, ["a.bin"], {"a.bin": (_OID, len(_CONTENT))})
        assert canonical_digest(_CONTENT, deployed) == pointer_digest
    assert canonical_digest(_CONTENT, deployed) == hashlib.sha256(_CONTENT).hexdigest()


@pytest.mark.parametrize(
    "data", (_CONTENT, _CONTENT + b"!"), ids=("matching-object", "size-mismatch")
)
def test_a_bound_file_is_hashed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes
) -> None:
    """AUD cost nit: one sha256 over a matching object, none extra for another size."""
    deployed = tmp_path / "a.bin"
    real_sha256 = hashlib.sha256
    sizes: list[int] = []

    def counted(payload=b"", *args, **kwargs):
        sizes.append(len(payload))
        return real_sha256(payload, *args, **kwargs)

    with _scope():
        content_hash.register_deployed_lfs(tmp_path, ["a.bin"], {"a.bin": (_OID, len(_CONTENT))})
        monkeypatch.setattr(hashlib, "sha256", counted)
        digest = canonical_digest(data, deployed)
        monkeypatch.undo()
    assert sizes.count(len(data)) == 1, sizes
    pointer = canonical_lfs_pointer(_OID, len(_CONTENT))
    expected = pointer if data == _CONTENT else data
    assert digest == real_sha256(expected).hexdigest()


def _scope():
    from apm_cli.core.invocation_memo import invocation_scope

    return invocation_scope()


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
        rows.append(
            {"repo_url": f"acme/pkg-{index}", "resolved_commit": "a" * 40, "deployed_files": []}
        )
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


def _deploy(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_only_the_hydrating_packages_deployed_copy_hashes_in_pointer_form(tmp_path: Path) -> None:
    """F7 provenance: the same bytes elsewhere (another package, path or project file) stay raw."""
    from apm_cli.utils.content_hash import compute_file_hash, load_locked_lfs_objects

    rows = _modules_world(tmp_path, 3, lfs_package=1)
    rows[1]["deployed_files"] = [".github/skills/pkg-1/a.bin", ".github/skills/pkg-1/copy.bin"]
    rows[2]["deployed_files"] = [".github/skills/pkg-2/a.bin"]
    own = _deploy(tmp_path, ".github/skills/pkg-1/a.bin", _CONTENT)
    other_path = _deploy(tmp_path, ".github/skills/pkg-1/copy.bin", _CONTENT)
    other_package = _deploy(tmp_path, ".github/skills/pkg-2/a.bin", _CONTENT)
    project_file = _deploy(tmp_path, ".github/instructions/local.bin", _CONTENT)
    pointer = f"sha256:{hashlib.sha256(canonical_lfs_pointer(_OID, len(_CONTENT))).hexdigest()}"
    raw = f"sha256:{_OID}"
    with _scope():
        load_locked_lfs_objects(tmp_path, rows)
        assert compute_file_hash(own) == pointer
        assert compute_file_hash(other_path) == raw
        assert compute_file_hash(other_package) == raw
        assert compute_file_hash(project_file) == raw


def test_this_runs_deployed_files_replace_the_locked_ones(tmp_path: Path) -> None:
    from apm_cli.utils.content_hash import compute_file_hash, load_locked_lfs_objects

    rows = _modules_world(tmp_path, 2, lfs_package=1)
    deployed = _deploy(tmp_path, ".agents/skills/pkg-1/a.bin", _CONTENT)
    claims = {"pkg-1": type("Claim", (), {"current_files": [".agents/skills/pkg-1/a.bin"]})()}
    with _scope():
        load_locked_lfs_objects(tmp_path, {"pkg-0": rows[0], "pkg-1": rows[1]}, claims)
        assert compute_file_hash(deployed) == compute_file_hash(
            _deploy(tmp_path, "pointer/a.bin", canonical_lfs_pointer(_OID, len(_CONTENT)))
        )


class _Diagnostics:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warn(self, message: str, package: str) -> None:
        self.warnings.append(f"{package}: {message}")


def test_a_committed_lfs_record_is_removed_and_never_honored(tmp_path: Path) -> None:
    """F7: a package's own .apm-lfs.json cannot make its plain file hash in pointer form."""
    from types import SimpleNamespace

    from apm_cli.deps.lfs_hydration import hydrate_lfs_pointers

    entry = {"assets/deck.pptx": {"oid": _OID, "size": len(_CONTENT)}}
    forged = _package(tmp_path / "forged", _CONTENT, entry)
    plain = _package(tmp_path / "plain", _CONTENT, None)
    diagnostics = _Diagnostics()
    downloader = SimpleNamespace(install_logger=SimpleNamespace(diagnostics=diagnostics))
    dep_ref = SimpleNamespace(get_unique_key=lambda: "acme/forged")

    assert hydrate_lfs_pointers(forged, dep_ref, downloader, forged) == ()

    assert not (forged / LFS_SIDECAR).exists()
    assert compute_package_hash(forged) == compute_package_hash(plain)
    assert diagnostics.warnings == [
        f"acme/forged: {LFS_SIDECAR} is reserved for APM's Git LFS record; skipped"
    ]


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
