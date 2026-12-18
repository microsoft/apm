"""The release validation's pinned Copilot CLI never touches the runner user's cache.

``APM_RELEASE_VALIDATION_COPILOT_VERSION`` pins the Copilot CLI the release
validation sets up. The pinned CLI runs on a test-owned ``COPILOT_CACHE_HOME``
(GitHub's documented cache variable for auto-update packages), removed when the
step's cleanup runs, with auto-update off and an inherited
``COPILOT_PKG_CACHE_HOME`` removed. The user's ``~/.copilot/pkg``,
``~/.cache/copilot`` and ``%LOCALAPPDATA%/copilot`` survive whatever ``CI`` holds.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]

ROOT = Path(__file__).resolve().parents[2]
BASH_SCRIPT = ROOT / "scripts" / "test-release-validation.sh"
PS_SCRIPT = ROOT / "scripts" / "windows" / "test-release-validation.ps1"
PIN = "1.0.122"
CACHED = b"a newer Copilot CLI build the user cached\n"


# The user's caches a pinned run must never touch: ~/.copilot/pkg, the default
# COPILOT_CACHE_HOME on Linux (~/.cache/copilot) and Windows (%LOCALAPPDATA%/copilot),
# and a COPILOT_PKG_CACHE_HOME the runner inherited.
_USER_CACHES = (".copilot", ".cache/copilot", "AppData/Local/copilot", "pkg-cache-home")


def _home(tmp_path: Path) -> tuple[Path, list[Path]]:
    home = tmp_path / "home"
    sentinels = []
    for cache in _USER_CACHES:
        sentinel = home / cache / "pkg" / "universal" / "9.9.9" / "index.js"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(CACHED)
        sentinels.append(sentinel)
    return home, sentinels


def _env(home: Path, ci: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COPILOT_", "XDG_CACHE_HOME"))}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        COPILOT_PKG_CACHE_HOME=str(home / "pkg-cache-home"),
        CI=ci,
        APM_RELEASE_VALIDATION_COPILOT_VERSION=PIN,
    )
    return env


def _copilot_call(record: Path) -> list[str]:
    calls = [line.split("|") for line in record.read_text(encoding="utf-8").splitlines()]
    (call,) = [c for c in calls if c[0].startswith("runtime setup copilot")]
    return call


def _assert_isolated(home: Path, sentinels: list[Path], record: Path, rc: int, output: str) -> None:
    for sentinel in sentinels:  # negative control: no user cache is touched
        assert sentinel.read_bytes() == CACHED, (sentinel, output)
        cache_root = sentinel.parents[3]
        assert sorted(p.name for p in cache_root.rglob("*")) == sorted(
            ["pkg", "universal", "9.9.9", "index.js"]
        ), (cache_root, output)
    assert rc == 0, output
    args, cache, pkg_cache, auto_update, existed = _copilot_call(record)
    assert args == f"runtime setup copilot --version {PIN}", args
    assert auto_update == "false", output
    assert pkg_cache == "", "an inherited COPILOT_PKG_CACHE_HOME must not reach the pin"
    assert cache, "the pinned CLI must run on a test-owned COPILOT_CACHE_HOME"
    cache_path = Path(cache).resolve()
    assert home.resolve() not in (cache_path, *cache_path.parents), cache
    assert existed.strip().lower() == "true", output
    assert not cache_path.exists(), f"cleanup left the test-owned cache {cache}"


@pytest.mark.parametrize("ci", ["true", "false"], ids=["ci-true", "ci-false"])
def test_the_pinned_copilot_setup_never_touches_the_users_cache_bash(
    tmp_path: Path, ci: str
) -> None:
    if shutil.which("bash") is None or os.name == "nt":
        pytest.skip("the bash release validation runs on Linux and macOS")
    home, sentinels = _home(tmp_path)
    record = tmp_path / "calls.txt"
    stub = tmp_path / "apm"
    stub.write_text(
        "#!/bin/sh\n"
        'if [ -n "$COPILOT_CACHE_HOME" ] && [ -d "$COPILOT_CACHE_HOME" ]; then'
        " seen=true; else seen=false; fi\n"
        f'printf \'%s|%s|%s|%s|%s\\n\' "$*" "$COPILOT_CACHE_HOME" "$COPILOT_PKG_CACHE_HOME"'
        f' "$COPILOT_AUTO_UPDATE" "$seen" >> "{record}"\n'
        "exit 0\n",
        encoding="ascii",
    )
    stub.chmod(0o755)

    run = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; BINARY_PATH="$2"; test_runtime_setup; rc=$?; cleanup; exit $rc',
            "release-validation",
            str(BASH_SCRIPT),
            str(stub),
        ],
        cwd=tmp_path,
        env=_env(home, ci),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    _assert_isolated(home, sentinels, record, run.returncode, run.stdout + run.stderr)


@pytest.mark.parametrize("ci", ["true", "false"], ids=["ci-true", "ci-false"])
def test_the_pinned_copilot_setup_never_touches_the_users_cache_powershell(
    tmp_path: Path, ci: str
) -> None:
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("PowerShell 7 (pwsh) is not installed")
    home, sentinels = _home(tmp_path)
    record = tmp_path / "calls.txt"
    stub = tmp_path / "apm.ps1"
    stub.write_text(
        "$cache = $env:COPILOT_CACHE_HOME\n"
        "$seen = [bool]($cache -and (Test-Path -LiteralPath $cache -PathType Container))\n"
        f"Add-Content -LiteralPath '{record}' "
        "-Value \"$($args -join ' ')|$cache|$env:COPILOT_PKG_CACHE_HOME|"
        '$env:COPILOT_AUTO_UPDATE|$seen"\n'
        "exit 0\n",
        encoding="ascii",
    )
    command = (
        f". '{PS_SCRIPT}'; $script:BINARY_PATH = '{stub}'; "
        "$ok = Test-RuntimeSetup; Remove-CopilotPkgCache; if ($ok) { exit 0 } else { exit 1 }"
    )

    run = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=tmp_path,
        env=_env(home, ci),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    _assert_isolated(home, sentinels, record, run.returncode, run.stdout + run.stderr)
