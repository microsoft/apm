"""A project install loads the user-wide MCP notice only when it writes a user-wide config.

PROMISE: P-OWN-cli-startup-import-budget -- the notice (#7323) names a Hermes or
Windsurf config every workspace reads; an install that writes only workspace MCP
configs (Claude Code, Copilot, Cursor) never loads it (#7354, the #7285 class).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-cli-startup-import-budget")]

_PROBE = """
import json, sys
from pathlib import Path
from apm_cli.install.mcp.write_receipts import journal_mcp_writes, note_mcp_write

class Logger:
    def warning(self, message):
        pass

with journal_mcp_writes(Path(sys.argv[1]), user_scope=False, logger=Logger()):
    note_mcp_write(sys.argv[2], "srv", None, {"name": "srv"})
print(json.dumps("apm_cli.install.mcp.user_wide_notice" in sys.modules))
"""


@pytest.mark.parametrize(
    ("runtime", "loaded"), [("claude", False), ("cursor", False), ("windsurf", True)]
)
def test_the_notice_loads_only_for_a_user_wide_write(
    tmp_path: Path, runtime: str, loaded: bool
) -> None:
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APM_HOME": str(home / ".apm"),
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(project), runtime],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) is loaded, result.stdout
