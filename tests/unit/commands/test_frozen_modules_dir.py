"""Package materialization creates the modules directory at both scopes."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from tests.unit.copilot_plugins._builders import write_legacy_package

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-filesystem.open_world_observation"),
]


@pytest.mark.parametrize("global_scope", [False, True], ids=["project", "user"])
def test_install_creates_modules_when_materializing_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, global_scope: bool
) -> None:
    home = tmp_path / "home"
    project = tmp_path / "project"
    workspace = home / ".apm" if global_scope else project
    workspace.mkdir(parents=True)
    home.mkdir(exist_ok=True)
    project.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.setenv("APM_NO_CACHE", "1")
    monkeypatch.setenv("APM_E2E_TESTS", "1")
    monkeypatch.chdir(project)

    package = tmp_path / "classic"
    write_legacy_package(package, name="classic")
    (workspace / "apm.yml").write_text(
        json.dumps(
            {"name": "consumer", "version": "1.0.0", "dependencies": {"apm": [str(package)]}}
        ),
        encoding="utf-8",
    )

    modules = workspace / "apm_modules"
    assert not modules.exists()
    args = ["install", "--no-policy", "--target", "copilot"]
    if global_scope:
        args.append("-g")
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert list(modules.rglob("apm.yml"))
