"""Contract for the shipped-entrypoint launch guard (#6295).

The guard parses each candidate test or script, so a launch is caught however
the formatter splits it; prose and a written console script are not launches.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.checks.contracts_shipped_entrypoint_launch import RULE_ID
from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-test-harness-launch")]

ROOT = Path(__file__).resolve().parents[3]
_TARGET = "tests/integration/test_tls_input_startup.py"
# Split so this module holds no launch form of its own.
_MOD = '"apm' + '_cli.cli"'
_ENTRY = "from apm_cli." + "entrypoint import main"

LAUNCHES = {
    "split-argv": f'subprocess.run(\n    [\n        sys.executable,\n        "-m",\n        {_MOD},\n    ]\n)\n',
    "argv-tuple": f'COMMAND = (sys.executable, "-m", {_MOD})\n',
    "shell-string": 'subprocess.run(f"{sys.executable} -m apm' + '_cli.cli install", shell=True)\n',
    "cli-program": 'CODE = "import sys; from apm_cli.' + 'cli import main; main()"\n',
    "entry-program": f'subprocess.run([sys.executable, "-c", "{_ENTRY}; main()"])\n',
    "runpy": f"runpy.run_module({_MOD})\n",
}
NOT_LAUNCHES = {
    "docstring": 'def f():\n    """Never start python -m apm' + '_cli.cli here."""\n',
    "message": 'MESSAGE = "do not run python -m apm' + '_cli.cli"\n',
    "console-script": f'SCRIPT = "#!/usr/bin/python\\n{_ENTRY}\\nmain()\\n"\n',
    "aliased-import-text": 'OLD = "from apm_cli.' + 'cli import main as cli_main"\n',
}


def _findings(snippet: str) -> list[int]:
    source = (ROOT / _TARGET).read_text(encoding="utf-8")
    report = run_selected_rules(ROOT, (RULE_ID,), source_overrides={_TARGET: source + snippet})
    assert report.failures == ()
    return [v.line for v in report.violations if v.rule_id == RULE_ID and v.path == _TARGET]


@pytest.mark.parametrize("shape", sorted(LAUNCHES))
def test_every_launch_shape_is_refused_at_its_line(shape: str) -> None:
    source_lines = (ROOT / _TARGET).read_text(encoding="utf-8").count("\n")
    lines = _findings(LAUNCHES[shape])
    assert len(lines) == 1, lines
    assert lines[0] > source_lines


@pytest.mark.parametrize("shape", sorted(NOT_LAUNCHES))
def test_prose_and_written_console_scripts_are_not_launches(shape: str) -> None:
    assert _findings(NOT_LAUNCHES[shape]) == []
