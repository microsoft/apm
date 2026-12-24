"""Installed-CLI checks for ``apm doctor --format json`` (#7359)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]


def _run_apm(
    apm_binary_path: Path,
    args: tuple[str, ...],
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(apm_binary_path), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def _base_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    for var in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        env.pop(var, None)
    return env


def test_doctor_format_json_matches_text_exit_code(tmp_path: Path, apm_binary_path: Path) -> None:
    """Installed ``apm doctor --format json`` emits one ASCII JSON doc with text exit code."""
    work_dir = tmp_path / "project"
    home_dir = tmp_path / "home"
    work_dir.mkdir()
    home_dir.mkdir()
    env = _base_env(home_dir)

    text_res = _run_apm(apm_binary_path, ("doctor",), work_dir, env)
    json_res = _run_apm(apm_binary_path, ("doctor", "--format", "json"), work_dir, env)

    assert json_res.returncode == text_res.returncode
    assert json_res.stdout.isascii()
    assert "\x1b[" not in json_res.stdout
    doc = json.loads(json_res.stdout)
    assert doc["schema_version"] == 1
    assert doc["command"] == "doctor"
    assert isinstance(doc["apm_version"], str) and doc["apm_version"]
    expected_ok = json_res.returncode == 0
    assert doc["ok"] is expected_ok
    assert doc["data"]["passed"] is expected_ok
    checks = doc["data"]["checks"]
    assert checks
    for entry in checks:
        assert set(entry.keys()) == {"name", "passed", "critical", "detail"}


def test_doctor_format_json_without_git_exits_one(tmp_path: Path, apm_binary_path: Path) -> None:
    """Without git on PATH, ``apm doctor --format json`` exits 1 with valid JSON."""
    work_dir = tmp_path / "project"
    home_dir = tmp_path / "home"
    empty_bin = tmp_path / "empty_bin"
    work_dir.mkdir()
    home_dir.mkdir()
    empty_bin.mkdir()
    env = _base_env(home_dir)
    env["PATH"] = str(empty_bin)

    res = _run_apm(apm_binary_path, ("doctor", "--format", "json"), work_dir, env)

    assert res.returncode == 1
    assert res.stdout.isascii()
    assert "\x1b[" not in res.stdout
    doc = json.loads(res.stdout)
    assert doc["schema_version"] == 1
    assert doc["command"] == "doctor"
    assert doc["ok"] is False
    assert doc["data"]["passed"] is False
    git_check = next(c for c in doc["data"]["checks"] if c["name"] == "git")
    assert git_check["passed"] is False
    assert git_check["critical"] is True
