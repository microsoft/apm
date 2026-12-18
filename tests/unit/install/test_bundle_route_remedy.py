"""The local-bundle route's remedy renders for the scope that printed it (#6823 FfeBf)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.bundle_route import folder_route_fix

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def test_the_user_scope_remedy_names_the_resolved_manifest_and_apm_install_g(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With APM_HOME overridden, the -g remedy names that home's apm.yml and says to run
    'apm install -g' without the bundle argument; it never names ~/.apm/apm.yml."""
    home = tmp_path / "custom-apm-home"
    monkeypatch.setenv("APM_HOME", str(home))

    fix = folder_route_fix(archive=False, user_scope=True)

    assert str(home / "apm.yml") in fix, fix
    assert "'apm install -g'" in fix and "without the bundle argument" in fix, fix
    assert "~/.apm/apm.yml" not in fix, fix


def test_the_project_remedy_names_apm_yml_and_apm_install(tmp_path: Path) -> None:
    """Control: the project remedy stays apm.yml plus a plain 'apm install'."""
    fix = folder_route_fix(archive=True, user_scope=False)

    assert "in apm.yml" in fix and "'apm install'" in fix, fix
    assert "-g" not in fix, fix
