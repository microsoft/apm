"""Unit tests for bare ``apm install`` project-root discovery (#4545)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-install-command-scope-selection"),
]


def _make_project(root: Path, *, name: str = "root-proj") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(
        f"name: {name}\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    (root / "CLAUDE.md").write_text("# Root instructions\n", encoding="utf-8")
    return root


def test_bare_install_from_subdir_discovers_project_root_and_restores_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    subdir = project / "src" / "nested"
    subdir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(subdir)

    runner = CliRunner()
    result = runner.invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert f"Using apm.yml at {project.resolve() / 'apm.yml'}" in result.output
    assert f"(project root: {project.resolve()})" in result.output
    assert Path.cwd().resolve() == subdir.resolve()
    assert not (subdir / "apm.yml").exists()
    assert not (subdir / "apm_modules").exists()


def test_bare_install_dry_run_from_subdir_previews_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    subdir = project / "docs"
    subdir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(subdir)

    runner = CliRunner()
    result = runner.invoke(cli, ["install", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert f"Using apm.yml at {project.resolve() / 'apm.yml'}" in result.output
    assert Path.cwd().resolve() == subdir.resolve()
    assert not (subdir / "apm.yml").exists()
    assert not (project / "apm.lock.yaml").exists()


def test_install_with_root_flag_keeps_cwd_source_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    subdir = project / "subdir"
    subdir.mkdir(parents=True)
    deploy_target = tmp_path / "deploy_out"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(subdir)

    runner = CliRunner()
    result = runner.invoke(cli, ["install", "--root", str(deploy_target)])

    assert result.exit_code == 1, result.output
    assert "No apm.yml found" in result.output
    assert "Using apm.yml at" not in result.output
    assert Path.cwd().resolve() == subdir.resolve()


def test_install_with_global_flag_ignores_project_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    subdir = project / "subdir"
    subdir.mkdir(parents=True)
    fake_home = tmp_path / "fakehome"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.delenv("APM_HOME", raising=False)
    monkeypatch.chdir(subdir)

    runner = CliRunner()
    result = runner.invoke(cli, ["install", "-g"])

    assert result.exit_code == 1, result.output
    assert "Using apm.yml at" not in result.output
    assert Path.cwd().resolve() == subdir.resolve()


def test_install_no_manifest_in_ancestors_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty" / "sub"
    empty.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(empty)

    runner = CliRunner()
    result = runner.invoke(cli, ["install"])

    assert result.exit_code == 1, result.output
    assert "No apm.yml found" in result.output
    assert Path.cwd().resolve() == empty.resolve()
    assert not (empty / "apm.yml").exists()


def test_install_positional_package_in_subdir_bootstraps_in_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    root_manifest_before = (project / "apm.yml").read_text(encoding="utf-8")
    subdir = project / "subdir"
    subdir.mkdir(parents=True)

    local_pkg = tmp_path / "local-pkg"
    (local_pkg / ".apm" / "skills" / "s1").mkdir(parents=True)
    (local_pkg / "apm.yml").write_text("name: local-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (local_pkg / ".apm" / "skills" / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: s1\n---\n# s1\n", encoding="utf-8"
    )

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(subdir)

    runner = CliRunner()
    result = runner.invoke(
        cli, ["install", os.fspath(local_pkg), "--target", "claude", "--no-policy"]
    )

    assert result.exit_code == 0, result.output
    assert "Using apm.yml at" not in result.output
    assert (subdir / "apm.yml").is_file()
    assert (project / "apm.yml").read_text(encoding="utf-8") == root_manifest_before
    assert Path.cwd().resolve() == subdir.resolve()


def test_bare_install_in_subdir_refuses_home_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_project(tmp_path / "home", name="stray-home")
    fresh = home / "work" / "fresh"
    fresh.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(fresh)

    runner = CliRunner()
    result = runner.invoke(cli, ["install"])

    assert result.exit_code == 1, result.output
    assert "Not using" in result.output
    assert "No apm.yml found" in result.output
    assert Path.cwd().resolve() == fresh.resolve()
    assert not (fresh / "apm.yml").exists()
    assert not (home / "apm.lock.yaml").exists()


def test_bare_install_in_subdir_under_ci_selects_frozen_mode_from_root_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "proj")
    lock_content = (
        "lockfile_version: '1'\n"
        "generated_at: '2026-01-01T00:00:00+00:00'\n"
        "dependencies: []\n"
    )
    (project / "apm.lock.yaml").write_text(lock_content, encoding="utf-8")
    subdir = project / "src" / "nested"
    subdir.mkdir(parents=True)
    monkeypatch.chdir(subdir)
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("APM_INSTALL_FAST_PATH", raising=False)

    runner = CliRunner()
    result = runner.invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert (project / "apm.lock.yaml").read_text(encoding="utf-8") == lock_content
    assert not (subdir / "apm.lock.yaml").exists()
    assert Path.cwd().resolve() == subdir.resolve()
