"""req-lk-012 binds ``cowork://`` deployed-file rows like project rows (#3701).

Every deployed file carries a canonical ``sha256`` envelope in
``deployed_file_hashes``. ``cowork://`` rows previously recorded none, so
their cleanup had no recorded provenance at all.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apm_cli.install.phases.lockfile import compute_deployed_hashes

pytestmark = pytest.mark.component


@pytest.mark.req("req-lk-012")
def test_cowork_deployed_file_hash_is_canonical_sha256_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cowork = tmp_path / "onedrive"
    text = cowork / "demo" / "SKILL.md"
    text.parent.mkdir(parents=True)
    text.write_bytes(b"line one\r\nline two\n")
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))

    hashes = compute_deployed_hashes(
        ["cowork://skills/demo", "cowork://skills/demo/SKILL.md"], tmp_path / "project"
    )

    canonical = hashlib.sha256(b"line one\nline two\n").hexdigest()
    assert hashes == {"cowork://skills/demo/SKILL.md": f"sha256:{canonical}"}


@pytest.mark.req("req-lk-012")
def test_cowork_locked_receipt_detects_modified_and_missing_skill(tmp_path, monkeypatch):
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.policy.ci_checks import verify_deployed_file_hashes

    cowork = tmp_path / "onedrive"
    deployed = cowork / "demo" / "SKILL.md"
    deployed.parent.mkdir(parents=True)
    deployed.write_bytes(b"original")
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))
    uri = "cowork://skills/demo/SKILL.md"
    hashes = compute_deployed_hashes([uri], tmp_path)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="owner/repo", deployed_files=[uri], deployed_file_hashes=hashes)
    )
    assert verify_deployed_file_hashes(tmp_path, lock) == ([], [])
    deployed.write_bytes(b"modified")
    drift, unresolved = verify_deployed_file_hashes(tmp_path, lock)
    assert not unresolved
    assert [entry.path for entry in drift] == [uri]
    deployed.unlink()
    assert verify_deployed_file_hashes(tmp_path, lock) == ([], [uri])
