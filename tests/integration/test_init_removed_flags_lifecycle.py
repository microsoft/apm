"""Installed-CLI contract: ``apm init --plugin`` / ``--marketplace`` were removed (#4073).

Each flag stays a hidden stub that writes nothing, exits 2 and names the
replacement command; ``apm plugin init`` carries the metadata options the
old flag offered.
"""

from __future__ import annotations

import json
import os

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
]


@pytest.mark.parametrize(
    ("flag", "replacement"),
    [("--plugin", "apm plugin init demo --yes"), ("--marketplace", "apm marketplace init")],
)
def test_removed_init_flag_exits_2_and_writes_nothing(
    tmp_path, apm_binary_path, flag, replacement
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(("init", "demo", flag, "--yes"), cwd=work, env=isolated.subprocess_env())

    assert result.returncode == 2, result.stdout + result.stderr
    assert f"Run: {replacement}" in result.stderr
    assert list(work.iterdir()) == []
    help_text = runner.run(("init", "--help"), cwd=work, env=isolated.subprocess_env()).stdout
    assert flag not in help_text


def test_plugin_init_writes_the_metadata_the_old_flag_offered(tmp_path, apm_binary_path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root
    work.mkdir(parents=True, exist_ok=True)

    result = runner.run(
        (
            "plugin",
            "init",
            "demo",
            "--yes",
            "--version",
            "2.3.4",
            "--author",
            "Ada",
            "--description",
            "Says hi",
        ),
        cwd=work,
        env=isolated.subprocess_env(),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    manifest = load_yaml(work / "demo" / "apm.yml")
    assert (manifest["version"], manifest["author"], manifest["description"]) == (
        "2.3.4",
        "Ada",
        "Says hi",
    )
    plugin = json.loads((work / "demo" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["version"] == "2.3.4"
    assert plugin["description"] == "Says hi"


def test_plugin_init_name_scaffolds_in_place(tmp_path, apm_binary_path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(
        ("plugin", "init", "--yes", "--name", "my-plugin"),
        cwd=work,
        env=isolated.subprocess_env(),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [path for path in work.iterdir() if path.is_dir()] == []
    assert load_yaml(work / "apm.yml")["name"] == "my-plugin"
    plugin = json.loads((work / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "my-plugin"


def test_removed_init_plugin_flag_forwards_name(tmp_path, apm_binary_path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(
        ("init", "--plugin", "--name", "my-plugin", "--yes"),
        cwd=work,
        env=isolated.subprocess_env(),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Run: apm plugin init --yes --name my-plugin" in result.stderr
    assert list(work.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "error"),
    [("bad/name", "Invalid project name 'bad/name'"), ("Bad-Name", "Invalid plugin name")],
)
def test_plugin_init_invalid_name_exits_nonzero_and_writes_nothing(
    tmp_path, apm_binary_path, name, error
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(
        ("plugin", "init", "--yes", "--name", name),
        cwd=work,
        env=isolated.subprocess_env(),
    )

    assert result.returncode != 0
    assert error in result.stdout + result.stderr
    assert list(work.iterdir()) == []


def test_plugin_init_without_name_keeps_the_directory_name(tmp_path, apm_binary_path) -> None:
    """#4075: without --name, scaffolding in place still names the plugin after its directory."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(("plugin", "init", "--yes"), cwd=work, env=isolated.subprocess_env())

    assert result.returncode == 0, result.stdout + result.stderr
    assert [path for path in work.iterdir() if path.is_dir()] == []
    assert load_yaml(work / "apm.yml")["name"] == "fresh"
    plugin = json.loads((work / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "fresh"


def test_plugin_init_positional_project_name_wins_over_name(tmp_path, apm_binary_path) -> None:
    """#4075: a positional PROJECT_NAME keeps its meaning; --name is ignored with one warning."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    work = isolated.work_root / "fresh"
    work.mkdir(parents=True)

    result = runner.run(
        ("plugin", "init", "demo", "--yes", "--name", "other"),
        cwd=work,
        env=isolated.subprocess_env(),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("--name 'other' ignored") == 1, output
    assert [path.name for path in work.iterdir()] == ["demo"]
    assert load_yaml(work / "demo" / "apm.yml")["name"] == "demo"
    plugin = json.loads((work / "demo" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "demo"
