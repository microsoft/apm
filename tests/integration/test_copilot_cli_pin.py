"""CI runs exactly the pinned Copilot CLI.

`apm runtime setup copilot --version X` installs X, and the CI check accepts
only the pinned version (never a newer build the launcher re-execs from its
cache, a missing platform package, or no version).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-runtime-descriptors", "P-OWN-ci-validation-topology"),
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
]

ROOT = Path(__file__).parents[2]
CHECK = ROOT / ".github/scripts/ci/check_copilot_cli_version.sh"
SETUP = ROOT / "scripts/runtime/setup-copilot.sh"


def _check(pin: str, output: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(CHECK), pin, output],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_pinned_version_is_accepted() -> None:
    result = _check("1.0.122", "GitHub Copilot CLI 1.0.122.")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "output",
    [
        # What run 49550149813 printed after installing the 1.0.122 pin: the
        # launcher re-exec'd a newer cached build.
        "GitHub Copilot CLI 1.0.127.",
        "GitHub Copilot CLI 1.0.1220",
        "GitHub Copilot CLI 11.0.122",
        "GitHub Copilot CLI 1.0.122-rc.1",
        "GitHub Copilot CLI 1.0.122.1",
        "GitHub Copilot CLI: no platform package found. Reinstall with "
        "`npm install -g @github/copilot` to fetch the package for your platform.",
        "",
    ],
)
def test_any_other_output_is_rejected_with_the_reason(output: str) -> None:
    result = _check("1.0.122", output)
    assert result.returncode == 1
    assert "1.0.122" in result.stderr or "no platform package" in result.stderr


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _setup(tmp_path: Path, args: list[str]) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run setup-copilot.sh with stub node/npm/copilot; return the npm install log path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "npm-install.txt"
    _stub(bin_dir, "node", 'echo "v22.0.0"')
    _stub(
        bin_dir,
        "npm",
        f'if [ "$1" = "--version" ]; then echo 10.0.0; else echo "$@" >> "{record}"; fi',
    )
    _stub(bin_dir, "copilot", 'echo "GitHub Copilot CLI 1.0.122."')
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(SETUP), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result, record


@pytest.mark.parametrize(
    ("args", "installed"),
    [
        (["1.0.122", "--vanilla"], "@github/copilot@1.0.122"),
        (["1.0.114-0", "--vanilla"], "@github/copilot@1.0.114-0"),
        (["latest", "--vanilla"], "@github/copilot@latest"),
        # Negative control: no --version keeps the user default, npm latest.
        (["--vanilla"], "@github/copilot"),
    ],
)
def test_runtime_setup_installs_the_requested_copilot_version(
    tmp_path: Path, args: list[str], installed: str
) -> None:
    result, record = _setup(tmp_path, args)

    assert result.returncode == 0, result.stdout + result.stderr
    assert record.read_text(encoding="utf-8").split() == ["install", "-g", installed]


@pytest.mark.parametrize(
    "version",
    [
        "npm:other-pkg",
        "file:../evil",
        "git+https://example.com/x.git",
        "../path",
        "1.0.122;id",
        "-1",
    ],
)
def test_runtime_setup_refuses_a_version_that_is_not_a_version(
    tmp_path: Path, version: str
) -> None:
    result, record = _setup(tmp_path, [version, "--vanilla"])

    assert result.returncode == 1
    assert "Invalid Copilot CLI version" in result.stdout + result.stderr
    assert not record.exists()


@pytest.mark.windows_compat
@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs pwsh")
@pytest.mark.parametrize("version", ["npm:other-pkg", "file:../evil", "../path"])
def test_windows_runtime_setup_refuses_a_version_that_is_not_a_version(
    tmp_path: Path, version: str
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "npm-install.txt"
    _stub(bin_dir, "npm", f'echo "$@" >> "{record}"')
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-File",
            str(ROOT / "scripts/runtime/setup-copilot.ps1"),
            "-Version",
            version,
            "-Vanilla",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert result.returncode == 1
    assert "Invalid Copilot CLI version" in result.stdout + result.stderr
    assert not record.exists()
