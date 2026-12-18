"""A ``--policy`` value that reads as a policy repository and names a local file (#6475).

PROMISE: P-LAW-outcome.status_matches_state -- the exit code and the one error
line match the refused state; a clear path form reads the file.
CELL: OP=audit SRC=file PRIM=policy SCOPE=project DEPTH=0 GATE=ci NET=none.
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

_REFUSED = (
    "[x] Policy 'contoso/.github' could not be loaded: Policy reference 'contoso/.github' "
    "names both a local file and a policy repository; prefix ./ to use the file, or remove it"
)


def test_a_policy_ref_naming_a_local_file_and_a_repository_fails_with_one_error(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "env", base_env=dict(os.environ))
    project = isolated.work_root / "project"
    (project / "contoso").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8"
    )
    (project / "contoso" / ".github").write_text(
        "name: local-file\nversion: 1.0.0\nenforcement: block\n", encoding="utf-8"
    )
    env = isolated.subprocess_env()
    subprocess.run(("git", "init", "-q"), cwd=project, env=env, check=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def audit(ref: str):
        return runner.run(
            ("audit", "--ci", "--policy", ref), cwd=project, env=env, scenario_id="policy-ref-kind"
        )

    refused, explicit = audit("contoso/.github"), audit("./contoso/.github")

    lines = (refused.stdout + refused.stderr).splitlines()
    assert refused.returncode == 1, lines
    assert [line for line in lines if "[x]" in line] == [_REFUSED], lines
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr
    assert "[x]" not in explicit.stdout + explicit.stderr
