"""APMLifecycle: an install that rewrites apm.lock.yaml never says "No changes" (#7112).

PROMISE: the install summary reports every lockfile write, whichever writer made it.
CELLS:
- OP=install SRC=local PRIM=skill+self-defined MCP: a lock still holding 0.42's legacy
  <VAR> MCP values is rewritten to the manifest's ${VAR}; the summary names the lock
  update, and the next install is byte-stable and says "No changes" (control).
OWNER: src/apm_cli/core/command_logger.py (InstallLogger.watching_lockfile, the summary).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_NO_CHANGES = "No changes -- install state already up to date"
_MANIFEST = """name: p
version: 1.0.0
targets: [claude]
dependencies:
  apm:
    - ./pkg
  mcp:
    - name: tok
      registry: false
      transport: stdio
      command: echo
      args: ["${API_TOKEN}"]
      env:
        API_TOKEN: ${API_TOKEN}
"""


def test_an_install_that_rewrites_the_lock_reports_it(tmp_path: Path, apm_binary_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    project = tmp_path / "project"
    skill = project / "pkg" / ".apm" / "skills" / "k"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: k\ndescription: k\n---\nk\n", encoding="utf-8")
    (project / "pkg" / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    (project / "apm.yml").write_text(_MANIFEST, encoding="utf-8")
    subprocess.run(("git", "init", "-q"), cwd=project, env=env, check=True)
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=300
    )
    first = runner.run(("install",), scenario_id="7112-first", cwd=project, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    lock = project / "apm.lock.yaml"
    # The lock a 0.42 install left: the root server's MCP values in the legacy form.
    legacy = lock.read_text(encoding="utf-8").replace("${API_TOKEN}", "<API_TOKEN>")
    lock.write_text(legacy, encoding="utf-8")

    rewrite = runner.run(("install",), scenario_id="7112-rewrite", cwd=project, env=env)

    rewritten = lock.read_bytes()
    assert rewrite.returncode == 0, rewrite.stdout + rewrite.stderr
    assert b"<API_TOKEN>" not in rewritten, rewritten
    assert _NO_CHANGES not in rewrite.stdout, rewrite.stdout
    assert "Updated apm.lock.yaml" in rewrite.stdout, rewrite.stdout

    again = runner.run(("install",), scenario_id="7112-again", cwd=project, env=env)

    assert again.returncode == 0, again.stdout + again.stderr
    assert lock.read_bytes() == rewritten
    assert _NO_CHANGES in again.stdout, again.stdout
