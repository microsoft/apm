"""Project installs protect the user workspace before writing.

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


@pytest.mark.parametrize("redirect", [False, True], ids=["fast", "root"])
def test_user_audit_remedy_and_project_install_guard(tmp_path, apm_binary_path, redirect):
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

    def run(*args, cwd=workspace):
        result = subprocess.run(
            [str(apm_binary_path), *args],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
        assert result.stdout.isascii() and result.stderr.isascii()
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
    env["APM_INSTALL_FAST_PATH"] = "1"
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_bytes((workspace / "apm.yml").read_bytes())
    before = snapshot()
    if redirect:
        rc, output = run("install", "--root", str(workspace), cwd=project)
    else:
        rc, output = run("install")
    assert rc != 0 and "'apm install -g'" in output, output
    assert snapshot() == before
    remedy = re.search(r"Run 'apm (install[^']*)'", output)
    assert remedy, output
    rc, output = run(*shlex.split(remedy.group(1)))
    assert rc == 0, output
    rc, output = run("audit", "--ci")
    assert rc == 0, output
    before = snapshot()
    rc, output = run("install")
    assert rc != 0 and "'apm install -g'" in output, output
    assert snapshot() == before

    rc, output = run("install", cwd=project)
    assert rc == 0, output
    project_skill = project / ".agents/skills/scope-test/SKILL.md"
    expected = project_skill.read_bytes()
    project_skill.unlink()
    rc, output = run("audit", "--ci", cwd=project)
    assert rc == 1 and "Run 'apm install' to re-sync deployed files with the lockfile." in " ".join(
        output.split()
    ), output
    assert "apm install -g" not in output
    rc, output = run("install", cwd=project)
    assert rc == 0, output
    assert project_skill.read_bytes() == expected
