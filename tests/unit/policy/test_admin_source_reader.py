"""The trusted admin-file reader (#3703 slice 2): only ENOENT means absent."""

from __future__ import annotations

import errno
import os

import pytest

from apm_cli.policy import admin_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome"),
]


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EIO])
def test_an_unreadable_admin_path_is_refused_never_absent(tmp_path, code: int) -> None:
    failure = admin_source._open_failure(OSError(code, os.strerror(code)), tmp_path / "p.yml")

    assert isinstance(failure, admin_source.AdminPolicyRefused), failure
    assert not isinstance(failure, admin_source.AdminFileAbsent)


def test_only_enoent_is_absent(tmp_path) -> None:
    failure = admin_source._open_failure(OSError(errno.ENOENT, "gone"), tmp_path / "p.yml")

    assert isinstance(failure, admin_source.AdminFileAbsent), failure


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_reader_returns_the_checked_bytes(tmp_path) -> None:
    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"name: admin\nversion: '1.0'\n")
    policy.chmod(0o644)

    assert admin_source.read_trusted(policy, system=False) == policy.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_admin_identity_changes_when_an_ancestor_changes(tmp_path, monkeypatch) -> None:
    """The identity covers every local extends ancestor, not only the leaf file."""
    leaf, parent = tmp_path / "admin.yml", tmp_path / "parent.yml"
    leaf.write_text("name: admin\nversion: '1.0'\nextends: ./parent.yml\n", encoding="utf-8")
    parent.write_text("name: parent\nversion: '1.0'\n", encoding="utf-8")
    for path in (leaf, parent):
        path.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(leaf))
    before = admin_source.admin_identity()

    parent.write_text("name: parent\nversion: '1.0'\nenforcement: block\n", encoding="utf-8")

    after = admin_source.admin_identity()
    assert len(before) == 2 and before[0] == after[0] and before[1] != after[1], (before, after)
