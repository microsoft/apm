"""The setup scripts' runnable check: success only when the runtime runs (#6582).

``require_runnable`` (setup-common.sh) and ``Assert-Runnable``
(setup-common.ps1) are the one check every runtime setup script calls after
installing. Each runs one ``--version`` probe and fails setup, with the
caller's remedy, when it exits non-zero. The PowerShell function runs under
every available host: on Windows CI that includes ``powershell.exe`` (5.1),
where native stderr under ``Stop`` would otherwise throw.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.utils.runtime_setup_codex import (
    codex_platform_name,
    run_setup,
    sha256,
    write_fake_archive,
    write_release_metadata,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-LAW-runtime.setup_success_means_runnable"),
]

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "runtime"
_RUNTIMES = ("copilot", "codex", "gemini", "llm")
_REMEDY = "Reinstall it with 'apm runtime setup demo'."


def _fake_runtime(directory: Path, *, code: int) -> Path:
    """A runtime whose --version writes to both streams and exits *code*."""
    if sys.platform == "win32":
        path = directory / "fake-runtime.cmd"
        path.write_text(
            f"@echo off\r\necho 9.9.9\r\n1>&2 echo note\r\nexit /b {code}\r\n", encoding="ascii"
        )
        return path
    path = directory / "fake-runtime"
    path.write_text(f"#!/bin/sh\necho 9.9.9\necho note >&2\nexit {code}\n", encoding="ascii")
    path.chmod(0o755)
    return path


def _bash(binary: Path) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    if bash is None or sys.platform == "win32":
        pytest.skip("bash setup scripts run on Linux and macOS")
    script = (
        f'source "{_SCRIPTS / "setup-common.sh"}"\n'
        f'require_runnable "{binary}" "Demo runtime" "{_REMEDY}"\n'
        'echo "AFTER-CHECK"\n'
    )
    return subprocess.run(
        [bash, "-c", script], capture_output=True, text=True, timeout=60, check=False
    )


def _powershell(host: str, tmp_path: Path, binary: Path) -> subprocess.CompletedProcess[str]:
    executable = shutil.which(host)
    if executable is None:
        pytest.skip(f"{host} is not available")
    text = (_SCRIPTS / "setup-common.ps1").read_text(encoding="utf-8")
    match = re.search(r"(?ms)^function Assert-Runnable \{.*?^\}", text)
    assert match is not None, "Assert-Runnable not found in setup-common.ps1"
    script = tmp_path / "assert-runnable.ps1"
    script.write_text(
        "\n".join(
            [
                '$ErrorActionPreference = "Stop"',
                'function Write-Success { param([string]$M) Write-Output "[OK] $M" }',
                'function Write-ErrorText { param([string]$M) Write-Output "[ERROR] $M" }',
                'function Write-Info { param([string]$M) Write-Output "[INFO] $M" }',
                match.group(0),
                f"Assert-Runnable -Binary '{binary}' -Name 'Demo runtime' -Remedy \"{_REMEDY}\"",
                'Write-Output "AFTER-CHECK"',
            ]
        )
        + "\n",
        encoding="ascii",
    )
    return subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_bash_check_fails_setup_when_version_fails(tmp_path: Path) -> None:
    result = _bash(_fake_runtime(tmp_path, code=1))

    assert result.returncode == 1, result.stdout + result.stderr
    assert "AFTER-CHECK" not in result.stdout
    assert "[+]" not in result.stdout
    assert "Demo runtime was installed but its version check failed: 9.9.9" in result.stdout
    assert _REMEDY in result.stdout
    link = re.search(r"Troubleshooting: (\S+)", result.stdout)
    assert link is not None, result.stdout
    url = urlparse(link.group(1))
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "microsoft.github.io",
        "/apm/reference/cli/runtime/",
    )


def test_bash_check_passes_a_runtime_that_runs(tmp_path: Path) -> None:
    result = _bash(_fake_runtime(tmp_path, code=0))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[+] Demo runtime installed successfully! Version: 9.9.9" in result.stdout
    assert "AFTER-CHECK" in result.stdout


@pytest.mark.parametrize("host", ("powershell", "pwsh"))
def test_powershell_check_reads_the_native_exit_code(host: str, tmp_path: Path) -> None:
    failed = _powershell(host, tmp_path, _fake_runtime(tmp_path, code=1))
    ran = _powershell(host, tmp_path, _fake_runtime(tmp_path, code=0))

    assert failed.returncode == 1, failed.stdout + failed.stderr
    assert "AFTER-CHECK" not in failed.stdout
    assert "[OK]" not in failed.stdout
    assert "version check failed (exit 1)" in failed.stdout
    assert _REMEDY in failed.stdout
    # A working runtime that writes to stderr still passes (5.1 would throw on it).
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "[OK] Demo runtime installed successfully!" in ran.stdout
    assert "AFTER-CHECK" in ran.stdout


def _runtime_body(code: int) -> str:
    return f"#!/bin/sh\necho 9.9.9\nexit {code}\n"


def _assert_setup_outcome(result: subprocess.CompletedProcess[str], name: str, code: int) -> None:
    output = result.stdout + result.stderr
    if code == 0:
        assert result.returncode == 0, output
        assert f"[+] {name} installed successfully! Version: 9.9.9" in result.stdout
        return
    assert result.returncode == 1, output
    assert f"[+] {name} installed successfully!" not in result.stdout
    assert f"{name} was installed but its version check failed" in result.stdout
    assert f"Reinstall it with 'apm runtime setup {name.split()[0].lower()}'" in result.stdout


@pytest.mark.parametrize("code", (1, 0))
def test_codex_setup_fails_when_the_installed_codex_cannot_run(tmp_path: Path, code: int) -> None:
    platform_name = codex_platform_name()
    if platform_name is None or sys.platform == "win32":
        pytest.skip("setup-codex.sh runs on Linux and macOS")
    tarball = tmp_path / f"codex-{platform_name}.tar.gz"
    metadata = tmp_path / "release.json"
    write_fake_archive(tarball, _runtime_body(code).encode("ascii"))
    write_release_metadata(metadata, asset_name=tarball.name, digest=sha256(tarball))

    result = run_setup(tmp_path, release_json=metadata, tarball=tarball)

    _assert_setup_outcome(result, "Codex runtime", code)


def _fake_python3(bin_dir: Path, llm_code: int) -> None:
    """A python3 whose venv holds an llm that exits *llm_code*; pip is a no-op."""
    llm = bin_dir / "llm-template"
    llm.write_text(_runtime_body(llm_code), encoding="ascii")
    (bin_dir / "python3").write_text(
        "#!/bin/sh\n"
        'if [ "$1 $2" = "-m venv" ]; then\n'
        '  mkdir -p "$4/bin"\n'
        f'  cp "{llm}" "$4/bin/llm"\n'
        "  printf '#!/bin/sh\\nexit 0\\n' > \"$4/bin/python\"\n"
        '  cp "$4/bin/python" "$4/bin/pip"\n'
        '  chmod +x "$4/bin/llm" "$4/bin/python" "$4/bin/pip"\n'
        "fi\n"
        "exit 0\n",
        encoding="ascii",
    )
    (bin_dir / "python3").chmod(0o755)


@pytest.mark.parametrize("code", (1, 0))
def test_llm_setup_fails_when_the_installed_llm_cannot_run(tmp_path: Path, code: int) -> None:
    if sys.platform == "win32":
        pytest.skip("setup-llm.sh runs on Linux and macOS")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_python3(bin_dir, code)
    env = {
        "HOME": str(tmp_path / "home"),
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
        "SHELL": "/bin/bash",
    }

    result = subprocess.run(
        ["bash", str(_SCRIPTS / "setup-llm.sh"), "--vanilla"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    _assert_setup_outcome(result, "LLM runtime", code)


# One next action when the installed Copilot CLI cannot run (an upstream build that
# crashes at load): set up a release that runs, through APM, never a raw npm command.
_COPILOT_REMEDY = (
    "Set up a Copilot CLI release that runs on this machine: "
    "apm runtime setup copilot --version <version>"
)


def _fake_copilot_toolchain(bin_dir: Path) -> None:
    """node 22 and npm 10; ``npm install -g`` installs a copilot that crashes at load."""
    copilot = bin_dir / "copilot-template"
    copilot.write_text(
        "#!/bin/sh\necho 'Error: Cannot find module (crash at load)' >&2\nexit 1\n",
        encoding="ascii",
    )
    scripts = {
        "node": "#!/bin/sh\necho v22.0.0\n",
        "npm": (
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo 10.0.0; exit 0; fi\n'
            f'cp "{copilot}" "{bin_dir}/copilot"\n'
            f'chmod +x "{bin_dir}/copilot"\n'
            "exit 0\n"
        ),
    }
    for name, body in scripts.items():
        (bin_dir / name).write_text(body, encoding="ascii")
        (bin_dir / name).chmod(0o755)


def test_copilot_setup_names_one_apm_action_when_copilot_cannot_run(tmp_path: Path) -> None:
    """A Copilot CLI that crashes at load fails setup with ONE next action, through APM."""
    if sys.platform == "win32":
        pytest.skip("setup-copilot.sh runs on Linux and macOS")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_copilot_toolchain(bin_dir)
    env = {
        "HOME": str(tmp_path / "home"),
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
    }

    result = subprocess.run(
        ["bash", str(_SCRIPTS / "setup-copilot.sh"), "--vanilla"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Copilot CLI was installed but its version check failed" in result.stdout
    assert f"[i] {_COPILOT_REMEDY}" in result.stdout, result.stdout
    assert "npm install" not in result.stdout, result.stdout


def test_the_windows_copilot_setup_names_the_same_one_action() -> None:
    """setup-copilot.ps1 passes Assert-Runnable the remedy the bash script prints."""
    text = (_SCRIPTS / "setup-copilot.ps1").read_text(encoding="utf-8")
    remedies = re.findall(r"Assert-Runnable [^\n]*-Remedy \"([^\"]*)\"", text)

    assert remedies == [_COPILOT_REMEDY], remedies


@pytest.mark.parametrize("extension", (".sh", ".ps1"))
@pytest.mark.parametrize("runtime", _RUNTIMES)
def test_every_setup_script_checks_its_runtime_through_the_shared_check(
    runtime: str, extension: str
) -> None:
    text = (_SCRIPTS / f"setup-{runtime}{extension}").read_text(encoding="utf-8")
    check = "require_runnable " if extension == ".sh" else "Assert-Runnable "

    assert text.count(check) == 1, f"setup-{runtime}{extension} must call {check.strip()} once"
    assert "version check failed" not in text, f"setup-{runtime}{extension} keeps its own check"
