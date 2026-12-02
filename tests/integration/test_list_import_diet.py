"""``apm list`` stays off the heavy import paths (report section 8, PERF-4).

Runs the verb in a fresh interpreter and checks the modules it loaded: no
GitPython, no other command module or ``commands._helpers``, no integrator
package members, no compilation, no tomlkit.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-list.read_only")]

_PROBE = (
    "import sys\n"
    "from click.testing import CliRunner\n"
    "from apm_cli.cli import cli\n"
    "CliRunner().invoke(cli, ['list', '-f', 'json'])\n"
    "heavy = ('git', 'apm_cli.commands._helpers', 'apm_cli.commands.deps',\n"
    "         'apm_cli.integration.agent_integrator', 'apm_cli.integration.dispatch',\n"
    "         'apm_cli.compilation', 'tomlkit')\n"
    "print(sorted(m for m in heavy if m in sys.modules))\n"
)


def test_list_import_path_stays_lean(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"
