"""Lockfile version gate for oci rows (#6989 promise 10, spec 0.1.106 item 2)."""

import pytest
import yaml

from apm_cli.deps import lockfile as lockfile_module
from apm_cli.deps.lockfile import (
    LockedDependency,
    LockFile,
    LockfileFormatError,
    UnsupportedLockfileVersionError,
    require_supported_lockfile_version,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-lockfile-version-gate")]

DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"
NGC = f"oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0@{DIGEST}"


def _oci_row(content_hash: str | None = "sha256:" + "1" * 64) -> LockedDependency:
    dep = LockedDependency.from_dependency_ref(DependencyReference.parse(NGC), None, 1, None)
    dep.content_hash = content_hash
    return dep


def _git_row() -> LockedDependency:
    dep = LockedDependency(repo_url="owner/repo", resolved_commit="a" * 40)
    dep.content_hash = "sha256:" + "2" * 64
    return dep


def test_an_oci_row_writes_lockfile_version_5_and_reads_back_framed(tmp_path):
    lock = LockFile(apm_version="1.1.0")
    lock.add_dependency(_oci_row())
    path = tmp_path / "apm.lock.yaml"
    lock.write(path)

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["lockfile_version"] == "5"
    (row,) = data["dependencies"]
    assert (row["source"], row["resolved_hash"]) == ("oci", DIGEST)
    assert row["resolved_url"] == f"oci://nvcr.io/nvidia/skills/openfold3-nim@{DIGEST}"
    again = LockFile.read(path)
    assert again.framed_content_hashes is True
    assert again.is_origin_recording_format() is True
    assert (
        again.dependencies[next(iter(again.dependencies))].to_dependency_ref().reference == DIGEST
    )


def test_a_lock_without_oci_rows_stays_at_version_4(tmp_path):
    lock = LockFile(apm_version="1.1.0")
    lock.add_dependency(_git_row())
    path = tmp_path / "apm.lock.yaml"
    lock.write(path)

    assert yaml.safe_load(path.read_text(encoding="utf-8"))["lockfile_version"] == "4"


def test_removing_the_last_oci_row_writes_version_4_again_for_a_pre_oci_reader(tmp_path):
    """Spec F8: "5" exactly while an oci entry exists; without one, "4" (a 1.0 reader's)."""
    path = tmp_path / "apm.lock.yaml"
    first = LockFile(apm_version="1.1.0")
    first.add_dependency(_oci_row())
    first.add_dependency(_git_row())
    first.write(path)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["lockfile_version"] == "5"

    rewrite = LockFile(apm_version="1.1.0")
    rewrite.add_dependency(_git_row())
    rewrite.write(path)

    declared = yaml.safe_load(path.read_text(encoding="utf-8"))["lockfile_version"]
    assert declared == "4"
    assert declared in PRE_OCI_READER


def test_the_evidence_record_round_trips_on_an_oci_row(tmp_path):
    """Spec F11: the optional per-entry evidence object (never the attestations key)."""
    row = _oci_row()
    row.evidence = {"class": "content-only", "payload_digests": ["sha256:" + "3" * 64]}
    lock = LockFile(apm_version="1.1.0")
    lock.add_dependency(row)
    path = tmp_path / "apm.lock.yaml"
    lock.write(path)

    (entry,) = yaml.safe_load(path.read_text(encoding="utf-8"))["dependencies"]
    assert entry["evidence"] == row.evidence
    assert "attestations" not in entry
    again = LockFile.read(path)
    assert next(iter(again.dependencies.values())).evidence == row.evidence
    lock.write(path)  # a rewrite keeps one evidence key, never a duplicate unknown field
    assert path.read_text(encoding="utf-8").count("evidence:") == 1


def test_an_oci_row_refuses_an_unframed_content_hash_stream():
    lock = LockFile(apm_version="1.1.0")
    lock.framed_content_hashes = False
    lock.add_dependency(_oci_row())

    with pytest.raises(
        LockfileFormatError, match=r"version 5 lock needs the framed content-hash stream"
    ):
        lock.to_yaml()


def test_version_5_is_read_and_the_next_version_is_refused():
    assert require_supported_lockfile_version({"lockfile_version": "5"}) == "5"

    with pytest.raises(
        UnsupportedLockfileVersionError, match=r"supported versions: 1, 2, 3, 4, 5$"
    ):
        require_supported_lockfile_version({"lockfile_version": "6"})


PRE_OCI_READER = frozenset({"1", "2", "3", "4"})  # the formats APM 1.0 reads


def test_a_pre_oci_reader_cannot_read_a_lock_holding_an_oci_row(tmp_path):
    lock = LockFile(apm_version="1.1.0")
    lock.add_dependency(_oci_row())
    path = tmp_path / "apm.lock.yaml"
    lock.write(path)

    declared = yaml.safe_load(path.read_text(encoding="utf-8"))["lockfile_version"]
    assert declared not in PRE_OCI_READER
    assert PRE_OCI_READER < lockfile_module.SUPPORTED_LOCKFILE_VERSIONS


def test_one_repository_on_several_registries_is_ordered_by_host_then_port():
    """Spec round 2 F46: equal (repo_url, virtual_path) keys tie-break on host, then port."""
    from pathlib import Path

    seed = Path(__file__).resolve().parents[3] / "fixtures" / "spec-conformance" / "lockfile"
    text = (seed / "oci-v5-one-repository-two-hosts.yml").read_text(encoding="utf-8")
    expected = [(d["host"], d.get("port")) for d in yaml.safe_load(text)["dependencies"]]
    lock = LockFile()
    for dep in reversed(LockFile.from_yaml(text).get_all_dependencies()):
        lock.add_dependency(dep)

    written = yaml.safe_load(lock.to_yaml())["dependencies"]

    assert [(d["host"], d.get("port")) for d in written] == expected
    assert expected == [
        ("mirror.example.com", None),
        ("mirror.example.com", 5000),
        ("nvcr.io", None),
    ]
