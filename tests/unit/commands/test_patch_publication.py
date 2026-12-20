"""Tests for retained patch publication and its manifest commit point."""

from pathlib import Path

import pytest

from apm_cli.commands._patch_publication import PatchPublication
from apm_cli.core.command_logger import CommandLogger

pytestmark = [
    pytest.mark.component("commands"),
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
]

_PACKAGE = "owner/repo"
_PATCH = "--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    path = tmp_path / "apm.yml"
    path.write_text(
        "name: consumer\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - owner/repo\n    - owner/second\n",
        encoding="utf-8",
    )
    return path


def test_manifest_change_after_artifact_write_is_preserved(
    manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.commands import _patch_publication

    root = manifest.parent
    publication = PatchPublication.prepare(root, Path("patches"))
    edited = manifest.read_bytes() + b"# concurrent edit\n"
    publish_artifact = _patch_publication._publish_artifact

    def edit_manifest(root: Path, path: str, content: bytes) -> None:
        publish_artifact(root, path, content)
        manifest.write_bytes(edited)

    monkeypatch.setattr(_patch_publication, "_publish_artifact", edit_manifest)
    with pytest.raises(ValueError, match=r"apm\.yml changed during export"):
        publication.publish(
            {_PACKAGE: _PATCH},
            {_PACKAGE: "repo@main.patch"},
            CommandLogger("export-patch"),
            dry_run=False,
        )
    assert manifest.read_bytes() == edited
    assert (root / "patches" / "repo@main.patch").read_bytes() == _PATCH.encode("utf-8")


def test_invalid_generated_patch_blocks_entire_batch(manifest: Path) -> None:
    root = manifest.parent
    original = manifest.read_bytes()
    publication = PatchPublication.prepare(root, Path("patches"))
    with pytest.raises(ValueError, match="Unsupported patch target"):
        publication.publish(
            {_PACKAGE: _PATCH, "owner/second": _PATCH.replace("rules.md", "apm.yml")},
            {_PACKAGE: "repo@main.patch", "owner/second": "second@main.patch"},
            CommandLogger("export-patch"),
            dry_run=False,
        )
    assert manifest.read_bytes() == original
    assert not (root / "patches").exists()


def test_failed_new_registration_preserves_existing_patch(
    manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.commands import _patch_publication

    root = manifest.parent
    logger = CommandLogger("export-patch")
    PatchPublication.prepare(root, Path("patches")).publish(
        {_PACKAGE: _PATCH}, {_PACKAGE: "repo@main.patch"}, logger, dry_run=False
    )
    original = manifest.read_bytes()

    def fail_write(*args: object, **kwargs: object) -> None:
        raise OSError("manifest write failed")

    monkeypatch.setattr(_patch_publication.PatchPublication, "_commit_manifest", fail_write)
    with pytest.raises(OSError, match="manifest write failed"):
        PatchPublication.prepare(root, Path("patches")).publish(
            {"owner/second": _PATCH}, {"owner/second": "repo@main.patch"}, logger, dry_run=False
        )
    assert manifest.read_bytes() == original
    assert (root / "patches" / "repo@main.patch").read_bytes() == _PATCH.encode("utf-8")


@pytest.mark.parametrize("changed", ["manifest", "existing", "new"])
def test_last_minute_edit_aborts_manifest_replace(manifest, monkeypatch, changed):
    from apm_cli.commands import _patch_publication

    root = manifest.parent
    logger = CommandLogger("export-patch")
    PatchPublication.prepare(root, Path("patches")).publish(
        {_PACKAGE: _PATCH}, {_PACKAGE: "one.patch"}, logger, dry_run=False
    )
    original = manifest.read_bytes()
    existing = root / "patches/one.patch"
    new = root / "patches/two.patch"
    edited = {"manifest": manifest, "existing": existing, "new": new}[changed]
    write = _patch_publication.atomic_write_text

    def race(path, data, **kwargs):
        if path == manifest:
            edited.write_bytes(b"concurrent edit")
        return write(path, data, **kwargs)

    monkeypatch.setattr(_patch_publication, "atomic_write_text", race)
    with pytest.raises(ValueError, match="changed during export"):
        PatchPublication.prepare(root, Path("patches")).publish(
            {"owner/second": _PATCH}, {"owner/second": "two.patch"}, logger, dry_run=False
        )
    assert edited.read_bytes() == b"concurrent edit"
    if edited != manifest:
        assert manifest.read_bytes() == original


def test_create_only_publication_preserves_racing_file(manifest, monkeypatch):
    from apm_cli.commands import _patch_publication

    write = _patch_publication.atomic_write_text
    original = manifest.read_bytes()

    def race(path, data, **kwargs):
        path.write_bytes(b"another writer")
        return write(path, data, **kwargs)

    monkeypatch.setattr(_patch_publication, "atomic_write_text", race)
    with pytest.raises(FileExistsError):
        PatchPublication.prepare(manifest.parent, Path("patches")).publish(
            {_PACKAGE: _PATCH},
            {_PACKAGE: "one.patch"},
            CommandLogger("export-patch"),
            dry_run=False,
        )
    assert (manifest.parent / "patches/one.patch").read_bytes() == b"another writer"
    assert manifest.read_bytes() == original


def test_manifest_bom_and_crlf_survive_publication(manifest):
    import codecs

    manifest.write_bytes(codecs.BOM_UTF8 + manifest.read_bytes().replace(b"\n", b"\r\n"))
    PatchPublication.prepare(manifest.parent, Path("patches")).publish(
        {_PACKAGE: _PATCH}, {_PACKAGE: "one.patch"}, CommandLogger("export-patch"), dry_run=False
    )
    result = manifest.read_bytes()
    assert result.startswith(codecs.BOM_UTF8)
    assert b"\n" not in result.replace(b"\r\n", b"")
