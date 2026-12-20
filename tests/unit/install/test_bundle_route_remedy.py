"""The local-bundle route's remedy renders for the scope that printed it (#6823 FfeBf)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.install.bundle_route import folder_route_fix, refuse_declared_bundle_servers
from apm_cli.models.apm_package import APMPackage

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


@pytest.mark.parametrize(
    ("dependency", "packed", "reads"),
    [("acme/kit", False, False), ("./vendor/kit", False, False), ("./vendor/kit", True, True)],
    ids=["remote", "local-folder", "local-bundle"],
)
def test_the_bundle_server_preflight_reads_apm_yml_only_for_a_local_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dependency: str, packed: bool, reads: bool
) -> None:
    """The declared-bundle server preflight (#7232) resolves targets, re-reading apm.yml,
    only when apm.yml declares a local packed bundle: other projects pay no stat or lstat
    on every install (cold install was +6 stat, +3 lstat) and see each manifest warning
    once. With a bundle, it still runs."""
    (tmp_path / "vendor" / "kit").mkdir(parents=True)
    if packed:
        (tmp_path / "vendor" / "kit" / "plugin.json").write_text('{"name": "kit"}\n')
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        f"name: c\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {dependency}\n",
        encoding="ascii",
    )
    monkeypatch.chdir(tmp_path)
    package = APMPackage.from_apm_yml(manifest)
    seen: list[str] = []
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def counted(path, *args, _real=real, **kwargs):
            seen.append(os.fspath(path))
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, counted)

    refuse_declared_bundle_servers(InstallScope.PROJECT, package, None)

    assert any(path.endswith("apm.yml") for path in seen) is reads, seen
