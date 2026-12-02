"""`apm run --list`: the 0.39 `apm list` scripts output, byte-for-byte, and nothing runs (#5756).

The expected strings are frozen captures of `apm list` before bare `apm list`
switched to the agent-config inventory; they must not be derived from the live
`list` command.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.commands.run import run

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I8")]

_SCRIPTS_MANIFEST = "name: x\nversion: 0.0.1\nscripts:\n  start: touch RAN\n  review: cat r.md\n"

_TABLE_0_39 = (
    "         Available Scripts        \n"
    "+--------------------------------+\n"
    "|     | Script       | Command   |\n"
    "|-----+--------------+-----------|\n"
    "| [>] | start        | touch RAN |\n"
    "|     | review       | cat r.md  |\n"
    "+--------------------------------+\n"
    "\n"
    " [>] = default script (runs when no script name specified)\n"
)

_NO_SCRIPTS_0_39 = (
    "[!] No scripts found.\n"
    "+---------------------  Add scripts to your apm.yml file ----------------------+\n"
    "| scripts:                                                                     |\n"
    '|   start: "codex run main.prompt.md"                                          |\n'
    '|   fast: "llm prompt main.prompt.md -m github/gpt-4o-mini"                    |\n'
    "+------------------------------------------------------------------------------+\n"
)


def _invoke(manifest, args):
    runner = CliRunner()
    with runner.isolated_filesystem():
        if manifest is not None:
            Path("apm.yml").write_text(manifest, encoding="utf-8")
        with patch(
            "apm_cli.core.script_runner.ScriptRunner.run_script",
            side_effect=AssertionError("apm run --list must run nothing"),
        ):
            result = runner.invoke(run, args, obj={})
        ran = Path("RAN").exists()
    return result, ran


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        pytest.param(_SCRIPTS_MANIFEST, _TABLE_0_39, id="scripts-table"),
        pytest.param("name: x\nversion: 0.0.1\n", _NO_SCRIPTS_0_39, id="no-scripts-panel"),
        pytest.param(None, _NO_SCRIPTS_0_39, id="no-manifest"),
    ],
)
def test_run_list_prints_the_0_39_list_output_and_runs_nothing(manifest, expected):
    result, ran = _invoke(manifest, ["--list"])

    assert result.exception is None, result.output
    assert result.exit_code == 0
    assert result.output == expected
    assert not ran


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--list", "start"], id="script-name"),
        pytest.param(["--list", "--param", "a=b"], id="param"),
    ],
)
def test_run_list_refuses_a_script_name_or_param_and_runs_nothing(args):
    result, ran = _invoke(_SCRIPTS_MANIFEST, args)

    assert result.exit_code == 2
    assert result.output.splitlines()[-1] == "Error: --list takes no SCRIPT_NAME or --param"
    assert "Available Scripts" not in result.output
    assert not ran
