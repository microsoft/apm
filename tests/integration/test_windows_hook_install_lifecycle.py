"""Run the PowerShell hooks written by a global install on Windows (#7699)."""

import json
import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.windows_compat,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-OWN-plugin-root-hook-command-vocabulary"),
    pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell command parsing"),
]


def test_global_hook_in_spaced_home(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "John Doe", base_env=dict(os.environ))
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("guard")
    handlers = [
        {"type": "command", "powershell": command}
        for command in ('& "./check/run.ps1" quoted', "./check/run.ps1 bare")
    ]
    factory.add_hook(package, "check", {"version": 1, "hooks": {"preToolUse": handlers}})
    factory.add_hook_asset(
        package,
        "check",
        PurePosixPath("run.ps1"),
        'Write-Output "ran $($args[0])"\n',
        executable=True,
    )
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": [str(package.root)]},
        },
        isolated.config_root / "apm.yml",
    )
    root = isolated.home / ".copilot"
    root.mkdir(exist_ok=True)
    env = isolated.subprocess_env()
    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("install", "-g", "--target", "copilot", "--no-policy"),
        scenario_id="windows-hook-spaced-home",
        cwd=isolated.work_root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads((root / "hooks/guard-check.json").read_text(encoding="utf-8"))
    commands = config["hooks"]["preToolUse"]
    assert len(commands) == 2
    for handler, expected in zip(commands, ("ran quoted", "ran bare"), strict=True):
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                handler["powershell"],
            ],
            cwd=isolated.work_root,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert completed.stdout.strip() == expected
