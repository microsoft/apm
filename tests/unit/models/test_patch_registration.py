"""Tests for consumer-owned retained patch registration."""

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from apm_cli.commands.export_patch import _unified_diff
from apm_cli.models.apm_package import APMPackage
from apm_cli.models.patch_registration import (
    PatchRegistration,
    load_root_patch_registrations,
    validate_patch,
)

pytestmark = [
    pytest.mark.component("models"),
    pytest.mark.promise("P-OWN-apm-package-manifest-construction"),
]

_REGISTRATION = {"package": "owner/repo", "path": "patches/rules@v1.patch"}


def _manifest(
    root: Path, registrations: object, dependencies: tuple[str, ...] = ("Owner/Repo#v1",)
) -> Path:
    path = root / "apm.yml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "dependencies": {"apm": list(dependencies)},
                "patches": registrations,
            }
        ),
        encoding="utf-8",
    )
    return path


def _artifact(root: Path) -> Path:
    path = root / _REGISTRATION["path"]
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(_unified_diff("old", "new", "rules.md").encode())
    return path


def test_canonical_owner_is_stable_across_refs(tmp_path: Path) -> None:
    _artifact(tmp_path)
    for ref in ("Owner/Repo#v1", "owner/repo#v2"):
        path = _manifest(tmp_path, [_REGISTRATION], (ref,))
        original_bytes = path.read_bytes()

        assert load_root_patch_registrations(tmp_path) == (PatchRegistration(**_REGISTRATION),)
        assert path.read_bytes() == original_bytes


def test_dependency_parse_does_not_grant_patch_intent(tmp_path: Path) -> None:
    path = _manifest(tmp_path, "ignored by package reader")
    package = APMPackage.from_apm_yml(path, create_config=False)
    assert not hasattr(package, "patches")
    with pytest.raises(ValueError, match="must be a list"):
        load_root_patch_registrations(tmp_path)


@pytest.mark.parametrize(
    ("registrations", "dependencies", "message"),
    [
        ([_REGISTRATION, dict(_REGISTRATION)], ("owner/repo",), "Duplicate patch registration"),
        ([_REGISTRATION], ("Owner/Repo#v1", "owner/repo#v2"), "one canonical remote"),
        ([_REGISTRATION], ("owner/another",), "one canonical remote"),
        ([_REGISTRATION], ("gitlab.com/owner/repo",), "one canonical remote"),
        ([dict(_REGISTRATION, package="Owner/Repo")], ("Owner/Repo",), "one canonical remote"),
        ([dict(_REGISTRATION, extra=True)], ("owner/repo",), "must contain package and path"),
    ],
)
def test_invalid_registration(
    tmp_path: Path, registrations: object, dependencies: tuple[str, ...], message: str
) -> None:
    _artifact(tmp_path)
    _manifest(tmp_path, registrations, dependencies)
    with pytest.raises(ValueError, match=message):
        load_root_patch_registrations(tmp_path)


def test_duplicate_nested_keys(tmp_path: Path) -> None:
    path = _manifest(tmp_path, [])
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "patches: []",
            "patches:\n- package: owner/repo\n  path: first.patch\n  path: second.patch",
        ),
        encoding="utf-8",
    )
    with pytest.raises(yaml.YAMLError, match="duplicate key"):
        load_root_patch_registrations(tmp_path)


@pytest.mark.parametrize(
    "path", ["/a.patch", "../a.patch", r"C:\a.patch", "dir/a.patch:stream", ".git/a.patch"]
)
def test_unsafe_artifact_path(tmp_path: Path, path: str) -> None:
    _manifest(tmp_path, [dict(_REGISTRATION, path=path)])
    with pytest.raises(ValueError, match="patch path"):
        load_root_patch_registrations(tmp_path)


def test_missing_and_linked_artifacts(tmp_path: Path) -> None:
    _manifest(tmp_path, [_REGISTRATION])
    with pytest.raises(ValueError, match="Cannot read retained patch"):
        load_root_patch_registrations(tmp_path)
    artifact = _artifact(tmp_path)
    target = artifact.with_name("target.patch")
    artifact.rename(target)
    try:
        artifact.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    with pytest.raises(ValueError, match="link or reparse point"):
        load_root_patch_registrations(tmp_path)


@pytest.mark.parametrize("path", ["apm.yml", "nested/APM.YAML", "tool.exe", "../rules.md"])
def test_rejects_unsupported_targets(path: str) -> None:
    with pytest.raises(ValueError, match=r"patch (target|path)"):
        validate_patch(_unified_diff("a\n", "b\n", path).encode())


@pytest.mark.parametrize(
    "data",
    [
        b"GIT binary patch\n",
        b"--- a/a\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n",
        b"--- a/a\n+++ b/b\n@@ -1 +1 @@\n-old\n+new\n",
        b"--- a/a\n+++ b/a\n@@ -1 +2,2 @@\n-old\n+new\n",
        b"--- a/a\n+++ b/a\n@@ -1 +1 @@\n-old\n+\xff\n",
        b"--- a/a\n+++ b/a\n@@ -1 +1 @@\n-old\n+<!-- Build ID: 123456789abc -->\n",
    ],
)
def test_rejects_malformed_or_unsupported_patches(data: bytes) -> None:
    with pytest.raises(ValueError):
        validate_patch(data)


def test_text_addition_and_repository_subtree() -> None:
    data = b"--- /dev/null\n+++ b/tools/hello.sh\n@@ -0,0 +1 @@\n+echo hello\n"
    validate_patch(data, repository_prefix="tools")
    with pytest.raises(ValueError, match="outside the package subtree"):
        validate_patch(data, repository_prefix="docs")


def test_reparse_point_component_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _manifest(tmp_path, [_REGISTRATION])
    artifact = _artifact(tmp_path)
    real_lstat = Path.lstat

    def lstat(path: Path) -> object:
        if path == artifact.parent:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return real_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="link or reparse point"):
        load_root_patch_registrations(tmp_path)


def test_overlapping_hunks_are_rejected() -> None:
    hunk = b"@@ -1 +1 @@\n-old\n+new\n"
    with pytest.raises(ValueError, match="overlap"):
        validate_patch(b"--- a/a\n+++ b/a\n" + hunk * 2)
