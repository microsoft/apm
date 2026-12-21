"""Audit remedies use the same scope as the drift they diagnose.

PROMISE: filesystem.open_world_observation, outcome.status_matches_state
CELL: OP=install|audit SCOPE=user GATE=policy NET=offline
"""

import json
import os
import re
import shlex
import subprocess

import pytest

from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-LAW-filesystem.open_world_observation", "P-LAW-outcome.status_matches_state"
    ),
]


def test_user_audit_remedy_and_project_install_guard(tmp_path, apm_binary_path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=os.environ)
    env = isolated.subprocess_env()
    workspace = isolated.home / ".apm"
    workspace.mkdir(exist_ok=True)
    env["APM_HOME"] = str(workspace)
    package = tmp_path / "fixture-package"
    (workspace / "apm.yml").write_text(
        json.dumps(
            {
                "name": "user",
                "version": "1.0.0",
                "targets": ["copilot"],
                "dependencies": {"apm": [package.as_posix()]},
            }
        ),
        encoding="utf-8",
    )
    skill = package / ".apm/skills/scope-test/SKILL.md"
    skill.parent.mkdir(parents=True)
    (package / "apm.yml").write_text("name: fixture-package\nversion: 1.0.0\n", encoding="utf-8")
    skill.write_text(
        "---\nname: scope-test\ndescription: Scope fixture\n---\nScope fixture\n",
        encoding="utf-8",
    )

    def run(*args):
        result = subprocess.run(
            [str(apm_binary_path), *args],
            cwd=workspace,
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
        return result.returncode, result.stdout + result.stderr

    def snapshot():
        return {
            path.relative_to(workspace): path.read_bytes() if path.is_file() else None
            for path in workspace.rglob("*")
        }

    policy = tmp_path / "policy.yml"
    policy.write_text(
        "name: fixture\nversion: 1.0.0\nenforcement: block\ndependencies:\n  deny: [contoso/blocked]\n",
        encoding="utf-8",
    )
    rc, output = run("config", "set", "policy-source", str(policy))
    assert rc == 0, output
    rc, output = run("install", "-g")
    assert rc == 0, output
    before = snapshot()
    rc, output = run("install")
    assert rc != 0 and "'apm install -g'" in output, output
    assert snapshot() == before

    deployed = isolated.home / ".agents/skills/scope-test/SKILL.md"
    deployed.unlink()
    rc, output = run("audit", "--ci")
    assert rc == 1, output
    remedies = re.findall(r"'apm (install[^']*)'", output)
    assert remedies, output
    for command in dict.fromkeys(remedies):
        args = shlex.split(command)
        assert "-g" in args, output
        rc, output = run(*args)
        assert rc == 0, output
    rc, output = run("audit", "--ci")
    assert rc == 0, output
