"""``apm runtime setup`` reports success only when the runtime it installed runs.

The setup scripts used to warn and exit 0 when the installed binary failed its
``--version`` check, so ``apm runtime setup`` printed ``[+] Successfully set up``
for a runtime that cannot start. A failing check now exits non-zero with a
remedy, and the command reports failure.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-runtime.setup_success_means_runnable"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX setup scripts; PowerShell runs on Windows"),
]

# npm-installed runtimes: a stub npm "installs" them without a network.
_NPM_RUNTIMES = ("copilot", "gemini")
# The next action each setup script prints when its runtime cannot run. Copilot's
# is one APM command (#6888): its raw npm remedy reinstalled the same broken build.
_REMEDIES = {
    "copilot": (
        "Set up a Copilot CLI release that runs on this machine: "
        "apm runtime setup copilot --version <version>"
    ),
    "gemini": "Reinstall it with 'npm install -g @google/gemini-cli'",
}


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _setup(tmp_path: Path, apm_binary_path: Path, runtime: str, runs: bool) -> CommandResult:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _stub(stubs, "node", 'echo "v22.11.0"')
    _stub(stubs, "npm", 'if [ "$1" = "--version" ]; then echo "10.9.0"; fi; exit 0')
    version = 'echo "1.0.0"; exit 0' if runs else 'echo "broken install" >&2; exit 1'
    _stub(stubs, runtime, version)
    env = isolated.subprocess_env()
    env["PATH"] = os.pathsep.join((str(stubs), env.get("PATH", os.environ["PATH"])))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    return runner.run(
        ("runtime", "setup", runtime, "--vanilla"),
        scenario_id="runtime-setup-runnable",
        cwd=isolated.work_root,
        env=env,
    )


@pytest.mark.parametrize("runtime", _NPM_RUNTIMES)
def test_setup_fails_when_the_installed_runtime_cannot_run(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    result = _setup(tmp_path, apm_binary_path, runtime, runs=False)
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    assert f"Successfully set up {runtime} runtime" not in output, output
    assert "[+]" not in output.split("version check failed", 1)[-1], output
    assert "version check failed" in output, output
    assert _REMEDIES[runtime] in output, output
    if runtime == "copilot":
        assert "npm install" not in output.split("version check failed", 1)[-1], output
    link = re.search(r"Troubleshooting: (\S+)", output)
    assert link is not None, output
    url = urlparse(link.group(1))
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "microsoft.github.io",
        "/apm/reference/cli/runtime/",
    ), output


@pytest.mark.parametrize("runtime", _NPM_RUNTIMES)
def test_setup_succeeds_when_the_installed_runtime_runs(
    tmp_path: Path, apm_binary_path: Path, runtime: str
) -> None:
    result = _setup(tmp_path, apm_binary_path, runtime, runs=True)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert f"[+] Successfully set up {runtime} runtime" in output, output
