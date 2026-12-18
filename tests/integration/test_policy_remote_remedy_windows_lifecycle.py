"""Windows: a printed safe.directory remedy is a literal command or no command at all.

PROMISE: P-OWN-policy-remote-origin-reader -- when git refuses a repository for
dubious ownership, discovery reports remote_unreadable. Its remedy names a
command only for a path that stays literal in cmd and PowerShell; pasted
verbatim into either shell, that command trusts exactly the repository and
discovery reads the remote again (source: src/apm_cli/policy/_remote.py
command_path_argument).
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.windows_compat,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-policy-remote-origin-reader"),
    pytest.mark.skipif(os.name != "nt", reason="exercises cmd and PowerShell"),
]

_ORIGIN = "https://git.example.invalid/acme/app.git"
_FALLBACK = "add this repository's path to git's safe.directory"
_COMMAND = "git config --global --add safe.directory "


def _world(
    tmp_path: Path, apm_binary_path: Path, folder: str
) -> tuple[Path, dict[str, str], ApmLifecycleRunner]:
    isolated = IsolatedApmEnvironment.create(tmp_path.resolve() / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    project = isolated.work_root / folder
    project.mkdir(parents=True)
    (project / "apm.yml").write_text("name: service\nversion: 1.0.0\n", encoding="utf-8")
    for args in (("init", "--quiet"), ("remote", "add", "origin", _ORIGIN)):
        subprocess.run(["git", *args], cwd=project, env=env, check=True, capture_output=True)
    env["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
    return project, env, ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=240)


def _status(runner: ApmLifecycleRunner, project: Path, env: dict[str, str], step: str) -> dict:
    result = runner.run(("policy", "status", "--json"), scenario_id=step, cwd=project, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "folder",
    ["$(New-Item pwned)", "$HOME", "a`whoami`", "%USERNAME%", "a&calc", "a'b", "a!b"],
)
def test_an_unusual_repository_name_gets_the_command_free_remedy(
    tmp_path: Path, apm_binary_path: Path, folder: str
) -> None:
    project, env, runner = _world(tmp_path, apm_binary_path, folder)

    report = _status(runner, project, env, "unusual")

    assert report["outcome"] == "remote_unreadable", report
    assert report["error"].endswith(_FALLBACK), report["error"]
    assert "git config" not in report["error"], report["error"]
    assert not any(project.parent.rglob("pwned")), "no part of the name ran"


def _run_in(shell: str, hint: str, env: dict[str, str], tmp_path: Path) -> None:
    if shell == "pwsh":
        encoded = base64.b64encode(hint.encode("utf-16-le")).decode("ascii")
        argv: list[str] = [shutil.which("pwsh") or "pwsh", "-NoProfile", "-NonInteractive"]
        argv += ["-EncodedCommand", encoded]
    else:
        script = tmp_path / "remedy.cmd"
        script.write_text(f"@{hint}\r\n", encoding="ascii")
        argv = ["cmd", "/d", "/c", str(script)]
    ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stdout + ran.stderr


@pytest.mark.parametrize("shell", ["pwsh", "cmd"])
def test_a_plain_path_with_a_space_gets_a_command_that_converges(
    tmp_path: Path, apm_binary_path: Path, shell: str
) -> None:
    project, env, runner = _world(tmp_path, apm_binary_path, "a b")

    before = _status(runner, project, env, "refused")
    hint = before["error"][before["error"].index(_COMMAND) :]
    _run_in(shell, hint, env, tmp_path)
    trusted = subprocess.run(
        ["git", "config", "--global", "--get-all", "safe.directory"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    after = _status(runner, project, env, "trusted")

    assert before["outcome"] == "remote_unreadable", before
    assert hint == f'{_COMMAND}"{hint[len(_COMMAND) + 1 : -1]}"', hint
    assert hint[len(_COMMAND) + 1 : -1] in trusted.stdout.splitlines(), trusted.stdout
    assert after["outcome"] != "remote_unreadable", after
