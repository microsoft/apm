"""Round-trip, identity and transaction checks for retained patch lock evidence."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockedDependency, LockFile, LockfileFormatError
from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope
from apm_cli.deps.patch_evidence import LockedPatchEvidence, PreparedPatchEvidence
from apm_cli.install.context import InstallContext
from apm_cli.install.errors import DirectDependencyError
from apm_cli.install.patch_preparation import PatchActivationPending
from apm_cli.install.phases.lockfile import LockfileBuilder
from apm_cli.install.transaction import InstallTransaction

pytestmark = pytest.mark.component("deps")

_UPSTREAM = "sha256:" + "a" * 64
_ARTIFACT = "sha256:" + "b" * 64
_IMAGE = "sha256:" + "c" * 64
_PATCH = LockedPatchEvidence("owner/repo", "patches/repo@main.patch", _ARTIFACT, _IMAGE)


def _dependency(package: str = "owner/repo", *, patched: bool = True) -> LockedDependency:
    evidence = replace(_PATCH, package=package) if patched else None
    return LockedDependency(package, content_hash=_UPSTREAM, patch=evidence)


def test_round_trip_preserves_upstream_and_ledger_evidence() -> None:
    lock = LockFile()
    prepared = PreparedPatchEvidence(_PATCH, _UPSTREAM)
    row = _dependency(patched=False)
    row.deployed_files = [".github/instructions/rules.instructions.md"]
    row.deployed_file_hashes = {row.deployed_files[0]: "sha256:" + "d" * 64}
    lock.add_dependency(prepared.bind(row))
    unpatched = _dependency("owner/plain", patched=False)
    lock.add_dependency(unpatched)
    other = _dependency("owner/second")
    other.patch = replace(_PATCH, package="owner/second", path="patches/second.patch")
    lock.add_dependency(other)

    restored = LockFile.from_yaml(lock.to_yaml())
    assert set(restored.patch_evidence()) == {"owner/repo", "owner/second"}
    locked = restored.dependencies["owner/repo"]
    assert locked.content_hash == _UPSTREAM
    assert locked.patch == _PATCH
    assert locked.deployed_file_hashes == row.deployed_file_hashes
    assert "patch" not in restored.dependencies["owner/plain"].to_dict()


@pytest.mark.parametrize("version", ["1", "2", "3", "4"])
def test_existing_lockfiles_keep_optional_patch_absent(version: str) -> None:
    lock = LockFile.from_yaml(
        f'lockfile_version: "{version}"\ndependencies:\n- repo_url: owner/repo\n'
    )
    assert lock.patch_evidence() == {}
    assert "patch" not in lock.dependencies["owner/repo"].to_dict()


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"hash": _ARTIFACT},
        replace(_PATCH, package="owner/other").to_lock_data(),
        replace(_PATCH, path="../outside.patch").to_lock_data(),
        replace(_PATCH, path="C:/outside.patch").to_lock_data(),
        replace(_PATCH, path="apm_modules/repo.patch").to_lock_data(),
        replace(_PATCH, hash="unverified").to_lock_data(),
        replace(_PATCH, image_hash="sha256:bad").to_lock_data(),
    ],
)
def test_rejects_malformed_patch_evidence(bad: object) -> None:
    data = _dependency(patched=False).to_dict()
    data["patch"] = bad
    with pytest.raises(LockfileFormatError, match="patch evidence"):
        LockedDependency.from_dict(data)


def test_rejects_transitive_and_missing_upstream_evidence() -> None:
    for key, value in [("depth", 2), ("content_hash", None), ("source", "local")]:
        data = _dependency().to_dict()
        data[key] = value
        with pytest.raises(LockfileFormatError, match="patch evidence"):
            LockedDependency.from_dict(data)


def test_rejects_duplicate_patch_fields_and_canonical_owners() -> None:
    data = _dependency().to_dict()
    raw = yaml.safe_dump({"dependencies": [data], "lockfile_version": "4"})
    duplicate = raw.replace(
        f"    hash: {_ARTIFACT}\n", f"    hash: {_ARTIFACT}\n    hash: {_IMAGE}\n"
    )
    assert duplicate != raw
    with pytest.raises(LockfileFormatError, match="Invalid lockfile YAML"):
        LockFile.from_yaml(duplicate)
    duplicate_owner = dict(data, repo_url="Owner/Repo")
    duplicate_owner.pop("patch")
    with pytest.raises(LockfileFormatError, match="Duplicate dependency with patch evidence"):
        LockFile.from_yaml(
            yaml.safe_dump({"dependencies": [data, duplicate_owner], "lockfile_version": "4"})
        )


def test_rejects_shared_patch_paths() -> None:
    lock = LockFile()
    lock.add_dependency(_dependency())
    lock.add_dependency(_dependency("owner/second"))
    with pytest.raises(LockfileFormatError, match="Conflicting patch evidence"):
        lock.to_yaml()


def test_prepared_patch_requires_the_same_upstream_hash() -> None:
    evidence = PreparedPatchEvidence(_PATCH, _UPSTREAM)
    with pytest.raises(ValueError, match="upstream hash does not match"):
        evidence.bind(LockedDependency("owner/repo", content_hash=_IMAGE))


def test_install_writer_does_not_replace_committed_evidence(tmp_path: Path) -> None:
    path = tmp_path / "apm.lock.yaml"
    prior = LockFile()
    prior.add_dependency(_dependency())
    path.write_text(prior.to_yaml(), encoding="utf-8")
    original = path.read_bytes()
    candidate = LockFile()
    candidate.add_dependency(_dependency(patched=False))
    builder = LockfileBuilder(InstallContext(project_root=tmp_path, apm_dir=tmp_path))
    with lockfile_write_scope(LockfileWriter.INSTALL):
        with pytest.raises(DirectDependencyError, match="Cannot change retained patch evidence"):
            builder._write_if_changed(candidate, path, LockFile)
    assert path.read_bytes() == original


def test_patch_evidence_stages_and_rolls_back_with_install_transaction(tmp_path: Path) -> None:
    path = tmp_path / "apm.lock.yaml"
    prior = LockFile()
    prior.add_dependency(_dependency(patched=False))
    path.write_text(prior.to_yaml(), encoding="utf-8")
    original = path.read_bytes()
    candidate = LockFile()
    candidate.add_dependency(_dependency())
    with pytest.raises(DirectDependencyError, match="deployment refused"):
        with (
            lockfile_write_scope(LockfileWriter.INSTALL),
            InstallTransaction(
                manifest_path=tmp_path / "apm.yml",
                apm_modules_dir=tmp_path / "apm_modules",
                validation=None,
                logger=None,
                acquire_lock=False,
            ),
        ):
            candidate.write(path, existing_lockfile=prior)
            staged = LockFile.read(path)
            assert staged is not None and staged.patch_evidence() == {"owner/repo": _PATCH}
            assert path.read_bytes() == original
            raise PatchActivationPending("deployment refused")
    assert path.read_bytes() == original


def _frozen_project(tmp_path: Path) -> tuple[Path, LockFile]:
    from hashlib import sha256

    artifact = tmp_path / _PATCH.path
    artifact.parent.mkdir()
    artifact.write_bytes(
        b"# base comment\n--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"
    )
    (tmp_path / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ndependencies: {apm: ['owner/repo#main']}\n"
        f"patches: [{{package: owner/repo, path: '{_PATCH.path}'}}]\n",
        encoding="utf-8",
    )
    row = _dependency()
    row.resolved_commit = "a" * 40
    row.resolved_ref = "main"
    row.patch = replace(_PATCH, hash=f"sha256:{sha256(artifact.read_bytes()).hexdigest()}")
    lock = LockFile()
    lock.add_dependency(row)
    (tmp_path / "apm.lock.yaml").write_bytes(lock.to_yaml().encode())
    return artifact, lock


@pytest.mark.parametrize(
    ("variation", "reason"),
    [
        ("bytes", "retained patch bytes differ"),
        ("path", "retained patch path differs"),
        ("missing-artifact", "Cannot read retained patch"),
        ("missing-registration", "retained patch registration is missing"),
        ("missing-evidence", "retained patch evidence is missing"),
    ],
)
def test_frozen_refuses_changed_patch_intent(tmp_path: Path, variation: str, reason: str) -> None:
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.models.apm_package import APMPackage

    artifact, lock = _frozen_project(tmp_path)
    manifest = tmp_path / "apm.yml"
    lock_path = tmp_path / "apm.lock.yaml"
    if variation == "bytes":
        artifact.write_bytes(artifact.read_bytes().replace(b"comment\n", b"comment\r\n"))
    elif variation == "path":
        new_path = artifact.with_name("different.patch")
        artifact.rename(new_path)
        manifest.write_bytes(
            manifest.read_bytes().replace(artifact.name.encode(), new_path.name.encode())
        )
    elif variation == "missing-artifact":
        artifact.unlink()
    elif variation == "missing-registration":
        manifest.write_bytes(manifest.read_bytes().split(b"patches:", 1)[0])
    else:
        lock.dependencies["owner/repo"].patch = None
        lock_path.write_bytes(lock.to_yaml().encode())

    original_lock = lock_path.read_bytes()
    request = InstallRequest(APMPackage.from_apm_yml(manifest), frozen=True)
    with pytest.raises(FrozenInstallError) as raised:
        InstallService.enforce_frozen(request)
    assert reason in str(raised.value) or any(reason in item for item in raised.value.reasons)
    assert lock_path.read_bytes() == original_lock


def test_matching_frozen_intent_passes_evidence_check(tmp_path: Path) -> None:
    from apm_cli.install.patch_preparation import load_patch_intents

    _, lock = _frozen_project(tmp_path)
    from apm_cli.install.service import InstallService

    InstallService.verify_patch_lock_intent(
        load_patch_intents(tmp_path),
        lock,
        frozen_disposition=InstallService.frozen_disposition(True),
    )


def test_upstream_transition_requires_verified_deployment_and_the_same_artifact():
    from dataclasses import replace

    from apm_cli.install.patch_preparation import PatchActivationPending
    from apm_cli.install.phases.lockfile import _refuse_patch_evidence_transition

    key = _PATCH.package
    before, after = LockFile(), LockFile()
    before.add_dependency(_dependency())
    after.add_dependency(
        replace(
            _dependency(),
            content_hash="sha256:" + "d" * 64,
            patch=replace(_PATCH, image_hash="sha256:" + "e" * 64),
        )
    )
    with pytest.raises(PatchActivationPending):
        _refuse_patch_evidence_transition(before, after)
    _refuse_patch_evidence_transition(before, after, verified=frozenset({key}))

    after.dependencies[key].patch = replace(_PATCH, hash="sha256:" + "f" * 64)
    with pytest.raises(PatchActivationPending):
        _refuse_patch_evidence_transition(before, after, verified=frozenset({key}))
