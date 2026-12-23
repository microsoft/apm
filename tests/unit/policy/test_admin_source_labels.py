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


@pytest.mark.parametrize("chosen", [None, "/etc/other-policy.yml"], ids=["unset", "also-set"])
def test_a_failed_policy_flag_beneath_the_admin_layer_is_not_called_a_selection(
    tmp_path, monkeypatch, chosen
) -> None:
    """#7586: the refusal names ``--policy`` when that is what failed, set variable or not."""
    from apm_cli.policy import admin_source
    from apm_cli.policy.discovery_support import PolicyFetchResult
    from apm_cli.policy.schema import ApmPolicy
    from apm_cli.policy.selected_source import explicit_source_kind

    monkeypatch.delenv("APM_POLICY_SOURCE", raising=False)
    if chosen:
        monkeypatch.setenv("APM_POLICY_SOURCE", chosen)
    admin = PolicyFetchResult(policy=ApmPolicy(), source="test seam: admin.yml", outcome="found")
    monkeypatch.setattr(admin_source, "admin_layer_for", lambda *_a, **_k: (admin, None))

    def discover(_root, **_options):
        return PolicyFetchResult(error="gone", outcome="cache_miss_fetch_fail")

    ref = "https://user:secret@policies.example.com/p.yml"
    result = admin_source.with_admin_layer(discover)(tmp_path, policy_override=ref)

    (failed,) = result.unavailable_sources
    assert failed.source == "--policy https://policies.example.com/p.yml"
    assert explicit_source_kind(failed.source) == "a named --policy source"
