"""Generate the v0.39.2 Claude golden for the R63 Antigravity entry-skip cell.

The cell tests/lifecycle/scenarios/test_file_routing.py::
test_antigravity_skips_an_untranslatable_hook_entry_and_keeps_claude asserts that
Claude's .claude/settings.json equals what v0.39.2 wrote for the same package.
Regenerate with the v0.39.2 engine (tag v0.39.2 = 7c7f7993):

    mkdir -p /tmp/apm-v0392 && git archive 7c7f7993 src | tar -x -C /tmp/apm-v0392
    PYTHONPATH=/tmp/apm-v0392/src .venv/bin/python \\
        tests/fixtures/antigravity_entry_skip/generate.py \\
        tests/fixtures/antigravity_entry_skip/claude-settings.v0.39.2.json
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # run as a script
from tests.utils.apm_launcher import apm_command, guarded_env


def _package(root: Path) -> Path:
    package = root / "f-skip"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "apm.yml").write_text("name: f-skip\nversion: 1.0.0\n", encoding="ascii")
    command = {"type": "command", "command": "./scripts/check.sh"}
    hooks = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "NotebookEdit", "hooks": [command]},
                {"matcher": "Bash", "hooks": [command]},
            ]
        }
    }
    (package / ".apm" / "hooks" / "guard.json").write_text(json.dumps(hooks), encoding="ascii")
    (package / "scripts" / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    return package


def main(output: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = _package(root)
        project = root / "project"
        (project / ".claude").mkdir(parents=True)
        (project / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii"
        )
        env = guarded_env({**os.environ, "HOME": str(root / "home"), "APM_NO_UPDATE_CHECK": "1"})
        for args in (("install", str(package)), ("approve", str(package)), ("install",)):
            subprocess.run(
                [*apm_command(instrumented=True), *args], cwd=project, env=env, check=True
            )
        shutil.copyfile(project / ".claude" / "settings.json", output)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
