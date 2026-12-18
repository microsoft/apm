"""Tests for retained patch publication and its manifest commit point."""

from pathlib import Path

import pytest

from apm_cli.commands._patch_publication import PatchPublication
from apm_cli.core.command_logger import CommandLogger

pytestmark = pytest.mark.component("commands")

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

    monkeypatch.setattr(_patch_publication, "write_yaml_text_atomic", fail_write)
    with pytest.raises(OSError, match="manifest write failed"):
        PatchPublication.prepare(root, Path("patches")).publish(
            {"owner/second": _PATCH}, {"owner/second": "repo@main.patch"}, logger, dry_run=False
        )
    assert manifest.read_bytes() == original
    assert (root / "patches" / "repo@main.patch").read_bytes() == _PATCH.encode("utf-8")
