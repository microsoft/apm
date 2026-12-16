"""A refused admin layer's label: the system file always reads "admin policy file";
only a set APM_TEST_ADMIN_POLICY_FILE carries "test seam: <path>" (#3703 slice 2)."""

from __future__ import annotations

import pytest

from apm_cli.policy import admin_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]


def test_a_refused_system_file_is_named_admin_policy_file(monkeypatch) -> None:
    monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)
    [(_path, label, _system)] = admin_source._candidates()

    line = admin_source.admin_failure_line(admin_source.refused_label(label), "cannot be read")

    assert line.startswith("admin policy file could not be loaded"), line
    assert "test seam" not in line, line


def test_only_the_set_seam_is_named_test_seam(monkeypatch, tmp_path) -> None:
    seam = tmp_path / "admin-policy.yml"
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))
    labels = [
        admin_source.refused_label(label) for _path, label, _system in admin_source._candidates()
    ]

    assert labels == [admin_source.ADMIN_FILE_LABEL, f"test seam: {seam}"], labels
