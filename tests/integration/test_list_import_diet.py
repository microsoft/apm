"""``apm list`` stays off the heavy import paths (report section 8, PERF-4).

Runs the verb in a fresh interpreter and checks the modules it loaded: no
GitPython, no other command module or ``commands._helpers``, no integrator
package members, no compilation, no tomlkit.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_launcher import assert_entered, guarded_env, startup_env

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-list.read_only")]

_PROBE = """
import atexit
import json
import os
import sys
from pathlib import Path

def report_imports(report):
    heavy = ('git', 'apm_cli.commands._helpers', 'apm_cli.commands.deps',
             'apm_cli.integration.agent_integrator', 'apm_cli.integration.dispatch',
             'apm_cli.compilation', 'tomlkit')
    report.write_text(json.dumps(sorted(m for m in heavy if m in sys.modules)), encoding="utf-8")

if report := os.environ.pop("APM_TEST_LIST_IMPORTS", None):
    atexit.register(report_imports, Path(report))
"""


def test_list_import_path_stays_lean(tmp_path: Path, apm_engine_command: tuple[str, ...]) -> None:
    report = tmp_path / "imports.txt"
    receipt = tmp_path / "entry.jsonl"
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "APM_TEST_LIST_IMPORTS": str(report),
    }
    result = subprocess.run(
        [*apm_engine_command, "list", "-f", "json"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=startup_env(guarded_env(env, entry_log=receipt), _PROBE, tmp_path / "probe"),
    )
    assert result.returncode == 0, result.stderr
    assert assert_entered(receipt) == 1
    assert "schema_version" in json.loads(result.stdout), result.stdout
    assert json.loads(report.read_text(encoding="utf-8")) == []
