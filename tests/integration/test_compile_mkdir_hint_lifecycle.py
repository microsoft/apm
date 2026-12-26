"""The mkdir remedy `apm compile` prints runs as printed (#8007).

PROMISE: P-LAW-outcome.printed_remedy_converges -- in a 40-column terminal
the hint for a project with no .apm/ keeps `mkdir -p .apm/instructions` on
one copy-pasteable line, and creating that directory makes the next compile
drop the hint.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_launcher import apm_command, guarded_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]


def test_compile_mkdir_hint_stays_on_one_line_at_40_columns(tmp_path: Path) -> None:
    """Real `apm compile` at COLUMNS=40: the mkdir hint is one whole line;
    after the printed step is done, the hint is gone."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: []\n", encoding="utf-8")
    env = guarded_env(
        {
            **os.environ,
            "HOME": str(tmp_path / "home"),
            "COLUMNS": "40",
            "TTY_COMPATIBLE": "1",
            "NO_COLOR": "1",
        }
    )
    argv = [*apm_command(instrumented=True), "compile"]

    def run_compile() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            cwd=str(project),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    first = run_compile()
    assert first.returncode == 1, first.stdout + first.stderr
    hint = "[i]    2. Or create local instructions: mkdir -p .apm/instructions"
    assert hint in first.stdout.splitlines(), first.stdout

    # The printed step, done portably (mkdir -p is not a Windows command).
    (project / ".apm" / "instructions").mkdir(parents=True)

    second = run_compile()
    assert second.returncode == 1, second.stdout + second.stderr
    assert "mkdir -p .apm/instructions" not in second.stdout + second.stderr
