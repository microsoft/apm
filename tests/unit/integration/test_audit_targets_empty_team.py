"""Audit target resolution reads a declared ``targets: []`` as declared (#6968)."""

from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-team.ci_judges_team_set_only")]


def test_a_declared_empty_team_audits_no_detected_harness_root(tmp_path: Path) -> None:
    """#6968 (E08 step 8, G1/J34 S2): targets: [] is declared, so audit never falls back
    to the detected .claude/ root; with nothing recorded it audits no target."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import resolve_audit_targets

    (tmp_path / ".claude").mkdir()
    manifest = "name: root\nversion: 0.0.0\ntargets: []\n"
    (tmp_path / "apm.yml").write_text(manifest, encoding="utf-8")

    assert resolve_audit_targets(tmp_path, lockfile=LockFile()) == []
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == manifest


def test_control_an_undeclared_team_outside_git_still_detects(tmp_path: Path) -> None:
    """Outside git there is no team inference: audit keeps its detection fallback."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import resolve_audit_targets

    (tmp_path / ".claude").mkdir()
    manifest = "name: root\nversion: 0.0.0\n"
    (tmp_path / "apm.yml").write_text(manifest, encoding="utf-8")

    names = [profile.name for profile in resolve_audit_targets(tmp_path, lockfile=LockFile())]

    assert "claude" in names
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == manifest
