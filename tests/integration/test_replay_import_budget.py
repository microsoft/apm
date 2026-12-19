"""A replay hit loads no parser or owner it does not use (#7116, owner: cli-startup-import-budget).

``apm install`` on an unchanged project replays its verified-state record. Two of its
checks pull in large modules on every hit even when there is nothing to judge:
the admin policy key (``verdict_policy._key_admin_policy``) and the personal overlay
check (``overlay_withhold.personal_replay_refusal``). With no admin policy file and no
personal state, neither may import the YAML stack, the policy schema, the overlay
owners or team inference; they load only once there is something to read.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-cli-startup-import-budget")]

_ADMIN_KEY_PROBE = """
import json, sys
from pathlib import Path
from apm_cli.install import verdict_policy
from apm_cli.install.verdict_core import Digest
from apm_cli.policy import admin_source
# The host's own admin file never decides the probe: the system path is an absent one.
admin_source.system_admin_policy_path = lambda: Path(sys.argv[1])
verdict_policy._key_admin_policy(Digest(b"k"))
heavy = ("yaml", "frontmatter", "toml", "apm_cli.policy.schema", "apm_cli.policy.discovery_support")
print(json.dumps(sorted(m for m in heavy if m in sys.modules)))
"""

_PERSONAL_PROBE = """
import json, sys
from pathlib import Path
from apm_cli.install.overlay_withhold import personal_replay_refusal
why = personal_replay_refusal(Path(sys.argv[1]), None, policy_constrains=False, probe_home=False)
prefixes = (
    "apm_cli.install.harness_overlay", "apm_cli.install.overlay_pull_risk",
    "apm_cli.install.overlay_policy", "apm_cli.install.overlay_services",
    "apm_cli.policy.schema", "apm_cli.core.team_inference",
)
print(json.dumps([why, sorted(m for m in sys.modules if m.startswith(prefixes))]))
"""


def _probe(source: str, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    # A developer's run: no admin seam, and not CI (CI skips the team notice check).
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("APM_TEST_ADMIN_POLICY") and k not in CI_ENV_VARS
    }
    return subprocess.run(
        [sys.executable, "-c", source, *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        timeout=120,
        check=False,
    )


def test_the_admin_policy_key_without_an_admin_file_loads_no_parser(tmp_path: Path) -> None:
    absent = tmp_path / "no-admin" / "policy.yml"

    result = _probe(_ADMIN_KEY_PROBE, str(absent), cwd=tmp_path)

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1]) == []


def test_the_personal_check_without_personal_state_loads_no_overlay_owner(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
    )

    result = _probe(_PERSONAL_PROBE, str(project), cwd=project)

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1]) == [None, []]
