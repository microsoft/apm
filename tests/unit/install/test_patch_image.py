"""Security and behavior tests for isolated retained patch images."""

from __future__ import annotations

import hashlib
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.commands.export_patch import _unified_diff
from apm_cli.install.patch_image import (
    PatchApplicationError,
    VerifiedPackageSource,
    patched_source_image,
)
from apm_cli.utils.content_hash import compute_package_hash

pytestmark = pytest.mark.component("install")

_MODIFICATION = b"--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"
_ADDITION = b"--- /dev/null\n+++ b/hooks/run.sh\n@@ -0,0 +1 @@\n+echo hello\n"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    (upstream / "rules.md").write_bytes(b"old\n")
    return upstream


def _evidence(source: Path) -> VerifiedPackageSource:
    return VerifiedPackageSource("owner/repo", "v1", compute_package_hash(source))


def test_modification_addition_and_isolation(source: Path) -> None:
    evidence = _evidence(source)
    data = b"# patch metadata with CRLF\r\n" + _MODIFICATION + _ADDITION
    with patched_source_image(source, evidence, data) as image:
        assert image.upstream == evidence
        assert image.patch_hash == "sha256:" + hashlib.sha256(data).hexdigest()
        assert image.image_hash != evidence.content_hash
        assert (image.path / "rules.md").read_bytes() == b"new\n"
        assert (image.path / "hooks/run.sh").read_bytes() == b"echo hello\n"
        assert not (image.path / "rules.md").samefile(source / "rules.md")
        image_path = image.path
    assert not image_path.exists()
    assert compute_package_hash(source) == evidence.content_hash
    assert not (source / "hooks").exists()


@pytest.mark.parametrize("extra", [b"", _ADDITION])
def test_opt_out_discards_image_after_validating_all_single_hunk_edits(source, extra):
    (source / "rules.md").write_bytes(b"different publisher text\n")
    artifact = _MODIFICATION + extra
    with patched_source_image(source, _evidence(source), artifact, allow_unused=True) as image:
        assert image.skipped
        assert (image.path / "rules.md").read_bytes() == b"different publisher text\n"
        assert not (image.path / "hooks").exists()


def test_opt_out_refuses_addition_collision_after_preimage_mismatch(source: Path) -> None:
    (source / "rules.md").write_bytes(b"different publisher text\n")
    (source / "hooks").mkdir()
    (source / "hooks/run.sh").write_bytes(b"existing publisher file\n")
    artifact = _MODIFICATION + _ADDITION
    with pytest.raises(PatchApplicationError, match="addition would overwrite"):
        with patched_source_image(source, _evidence(source), artifact, allow_unused=True):
            pytest.fail("addition collision was hidden by opt-out")


def test_refuses_stale_and_missing_source_evidence(source: Path) -> None:
    evidence = _evidence(source)
    (source / "rules.md").write_bytes(b"changed after verification\n")
    with pytest.raises(PatchApplicationError, match="verified content hash"):
        with patched_source_image(source, evidence, _MODIFICATION):
            pytest.fail("unverified source exposed")
    with pytest.raises(PatchApplicationError, match="identity and content hash"):
        with patched_source_image(source, replace(evidence, content_hash=""), _MODIFICATION):
            pytest.fail("missing evidence accepted")


def test_legacy_requires_independent_framed_evidence(source: Path) -> None:
    evidence = replace(
        _evidence(source), content_hash=compute_package_hash(source, framed=False), framed=False
    )
    with pytest.raises(PatchApplicationError, match="framed upstream content hash"):
        with patched_source_image(source, evidence, _MODIFICATION):
            pytest.fail("ambiguous legacy hash accepted")
    evidence = replace(evidence, framed_content_hash=compute_package_hash(source))
    with patched_source_image(source, evidence, _MODIFICATION) as image:
        assert image.upstream.content_hash == evidence.content_hash


@pytest.mark.parametrize(
    ("before", "after", "upstream", "expected"),
    [
        ("old\n", "new\n", b"offset\nold\n", b"offset\nnew\n"),
        ("old", "new", b"old", b"new"),
        ("", "new\n", b"", b"new\n"),
    ],
)
def test_exact_exported_hunks(
    source: Path, before: str, after: str, upstream: bytes, expected: bytes
) -> None:
    (source / "rules.md").write_bytes(upstream)
    patch = _unified_diff(before, after, "rules.md").encode()
    with patched_source_image(source, _evidence(source), patch) as image:
        assert (image.path / "rules.md").read_bytes() == expected


def test_multiple_exported_hunks_with_line_offsets(source: Path) -> None:
    middle = "".join(f"line {index}\n" for index in range(10))
    before = f"first\n{middle}last\n"
    after = f"new first\n{middle}new last\n"
    (source / "rules.md").write_bytes(("prefix\n" + before).encode())
    patch = _unified_diff(before, after, "rules.md").encode()
    assert patch.count(b"@@ -") == 2
    with patched_source_image(source, _evidence(source), patch) as image:
        assert (image.path / "rules.md").read_bytes() == ("prefix\n" + after).encode()


@pytest.mark.parametrize(
    ("upstream", "message"),
    [
        (b"publisher\nb\nc\nd\ntail\n", None),
        (b"publisher\nb\ntail\nd\nother\ntail\n", "ambiguous offsets"),
        (b"publisher\nb\nc\nd\nupdated\n", "postimage is already present"),
    ],
)
def test_opt_out_checks_later_hunks_after_a_mismatch(source: Path, upstream, message):
    from apm_cli.install.patch_image import PatchPreimageMismatch

    (source / "rules.md").write_bytes(upstream)
    patch = _MODIFICATION + b"@@ -5 +5 @@\n-tail\n+updated\n"
    if message:
        with pytest.raises(PatchApplicationError, match=message):
            with patched_source_image(source, _evidence(source), patch, allow_unused=True):
                pytest.fail("invalid later hunk was hidden by opt-out")
    else:
        with pytest.raises(PatchPreimageMismatch):
            with patched_source_image(source, _evidence(source), patch):
                pytest.fail("ordinary mismatch was ignored")
        with patched_source_image(source, _evidence(source), patch, allow_unused=True) as image:
            assert image.skipped
            assert (image.path / "rules.md").read_bytes() == upstream
    assert (source / "rules.md").read_bytes() == upstream


def test_opt_out_refuses_overlapping_relocated_hunks(source: Path) -> None:
    (source / "rules.md").write_bytes(b"old\nsecond\n")
    patch = _MODIFICATION + b"@@ -5 +5 @@\n-old\n+other\n"
    with pytest.raises(PatchApplicationError, match="overlaps an earlier hunk"):
        with patched_source_image(source, _evidence(source), patch, allow_unused=True):
            pytest.fail("overlap was hidden by opt-out")


def test_opt_out_refuses_nonfinal_no_newline_marker(source: Path) -> None:
    patch = _MODIFICATION + b"\\ No newline at end of file\n@@ -5 +5 @@\n-tail\n+updated\n"
    with pytest.raises(PatchApplicationError, match="no-newline marker"):
        with patched_source_image(source, _evidence(source), patch, allow_unused=True):
            pytest.fail("malformed patch accepted by opt-out")


@pytest.mark.parametrize(
    ("upstream", "patch", "message"),
    [
        (b"prefix\nold\nold\n", _MODIFICATION, "ambiguous offsets"),
        (b"Old\n", _MODIFICATION, "preimage does not match"),
        (b"new\nold\n", _MODIFICATION, "postimage is already present"),
        (
            b"old\nextra\n",
            _unified_diff("old\n", "old\nextra\n", "rules.md").encode(),
            "postimage is already present",
        ),
        (b"old\n", _MODIFICATION + b"@@ -1 +1 @@\n-old\n+new\n", "overlap"),
        (b"old\n", b"--- a/a\n+++ b/a\n@@ -1 +1,2 @@\n-a\n+b\n", "Truncated"),
        (b"\xff\n", _MODIFICATION, "not UTF-8"),
        (b"old\x00\n", _MODIFICATION, "binary data"),
        (b"<!-- Generated by APM CLI -->\nold\n", _MODIFICATION, "APM-generated output"),
    ],
)
def test_refuses_inapplicable_hunks(
    source: Path, upstream: bytes, patch: bytes, message: str
) -> None:
    from apm_cli.install.patch_image import PatchPreimageMismatch

    (source / "rules.md").write_bytes(upstream)
    with pytest.raises(PatchApplicationError, match=message) as failure:
        with patched_source_image(source, _evidence(source), patch):
            pytest.fail("invalid image exposed")
    assert isinstance(failure.value, PatchPreimageMismatch) == (
        message == "preimage does not match"
    )
    assert (source / "rules.md").read_bytes() == upstream


@pytest.mark.parametrize(
    ("path", "boundary", "message"),
    [
        ("../rules.md", {}, "traversal"),
        ("/rules.md", {}, "patch path"),
        ("rules.md", {"repository_prefix": "skills/demo"}, "outside the package subtree"),
        ("apm.yml", {}, "Unsupported patch target"),
        (".apm-pin", {}, "Unsupported patch target"),
        ("bin/tool.exe", {}, "Unsupported patch target"),
        ("RULES.md", {}, "case-insensitive path alias"),
        ("rules.md", {"package_file": "other.md"}, "outside the selected package file"),
        ("missing.md", {}, "source file is missing"),
    ],
)
def test_target_boundaries(source: Path, path: str, boundary: dict[str, str], message: str) -> None:
    patch = _unified_diff("old\n", "new\n", path).encode()
    with pytest.raises(PatchApplicationError, match=message):
        with patched_source_image(source, _evidence(source), patch, **boundary):
            pytest.fail("unsafe image exposed")


def test_subtree_and_single_file_mapping(source: Path) -> None:
    patch = _MODIFICATION.replace(b"rules.md", b"skills/rules.md")
    with patched_source_image(
        source, _evidence(source), patch, repository_prefix="skills", package_file="rules.md"
    ) as image:
        assert (image.path / "rules.md").read_bytes() == b"new\n"


def test_addition_cannot_overwrite(source: Path) -> None:
    patch = _ADDITION.replace(b"hooks/run.sh", b"rules.md")
    with pytest.raises(PatchApplicationError, match="addition would overwrite"):
        with patched_source_image(source, _evidence(source), patch):
            pytest.fail("existing file overwritten")


def test_later_file_failure_exposes_no_image(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install import patch_image

    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(patch_image, "gettempdir", lambda: str(staging))
    evidence = _evidence(source)
    later = _MODIFICATION.replace(b"rules.md", b"missing.md")
    with pytest.raises(PatchApplicationError, match=r"missing\.md"):
        with patched_source_image(source, evidence, _MODIFICATION + later):
            pytest.fail("partially applied image exposed")
    assert list(staging.iterdir()) == []
    assert compute_package_hash(source) == evidence.content_hash


def test_rejects_real_symlink(source: Path) -> None:
    evidence = _evidence(source)
    try:
        (source / "linked").symlink_to(source / "rules.md")
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    with pytest.raises(PatchApplicationError, match="link or reparse point"):
        with patched_source_image(source, evidence, _MODIFICATION):
            pytest.fail("symlink accepted")


def test_rejects_reparse_point(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    evidence = _evidence(source)
    real_lstat = Path.lstat

    def lstat(path: Path) -> object:
        if path == source / "rules.md":
            return SimpleNamespace(
                st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return real_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(PatchApplicationError, match="link or reparse point"):
        with patched_source_image(source, evidence, _MODIFICATION):
            pytest.fail("reparse point accepted")


def test_preimage_mismatch_cannot_mask_a_later_unsafe_target(source: Path) -> None:
    from apm_cli.install.patch_image import PatchPreimageMismatch

    (source / "rules.md").write_bytes(b"changed upstream\n")
    (source / "unsafe.md").write_bytes(b"binary\x00\n")
    patch = _MODIFICATION + _unified_diff("old\n", "new\n", "unsafe.md").encode()
    with pytest.raises(PatchApplicationError, match="binary data") as failure:
        with patched_source_image(source, _evidence(source), patch):
            pytest.fail("unsafe image exposed")
    assert not isinstance(failure.value, PatchPreimageMismatch)
