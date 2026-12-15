"""`apm run --list`: the 0.39 `apm list` scripts output, byte-for-byte, and nothing runs (#5756).

The expected strings are frozen captures of `apm list` before bare `apm list`
switched to the agent-config inventory; they must not be derived from the live
`list` command.
"""

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from apm_cli.commands.run import run

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I8")]

_SCRIPTS_MANIFEST = "name: x\nversion: 0.0.1\nscripts:\n  start: touch RAN\n  review: cat r.md\n"

_TABLE_0_39 = (  # plain operands list as written since #6280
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


# Ported from tests/unit/test_list_command.py (the 0.39 `apm list` renderer
# moves here; bare `apm list` switches to the inventory, #5756).

_MOD = "apm_cli.commands.run"
_SCRIPTS_MULTI = {
    "start": "apm run main.prompt.md",
    "fast": "llm prompt main.prompt.md -m github/gpt-4o-mini",
}
_SCRIPTS_NO_DEFAULT = {"build": "echo building", "test": "pytest"}


def _invoke_patched(scripts, console="real", **patches):
    with ExitStack() as stack:
        listing = stack.enter_context(patch(f"{_MOD}._list_available_scripts"))
        if isinstance(scripts, Exception):
            listing.side_effect = scripts
        else:
            listing.return_value = scripts
        for name, kwargs in patches.items():
            stack.enter_context(patch(f"{_MOD}.{name}", **kwargs))
        if console != "real":
            stack.enter_context(patch(f"{_MOD}._get_console", return_value=console))
        return CliRunner().invoke(run, ["--list"], obj={})


def test_no_scripts_panel_fallback_on_import_or_name_error():
    for error in (ImportError("no rich"), NameError("name error")):
        result = _invoke_patched({}, _rich_panel={"side_effect": error})

        assert result.exit_code == 0
        assert result.output == (
            "[!] No scripts found.\n"
            "[i] Add scripts to your apm.yml file:\n"
            "scripts:\n"
            '  start: "codex run main.prompt.md"\n'
            '  fast: "llm prompt main.prompt.md -m github/gpt-4o-mini"\n'
        )


def test_no_scripts_panel_gets_the_example_block():
    panels = []
    result = _invoke_patched(
        {}, _rich_panel={"side_effect": lambda content, **kw: panels.append((content, kw))}
    )

    assert result.exit_code == 0
    assert panels == [
        (
            'scripts:\n  start: "codex run main.prompt.md"\n'
            '  fast: "llm prompt main.prompt.md -m github/gpt-4o-mini" ',
            {"title": "[i] Add scripts to your apm.yml file", "style": "blue"},
        )
    ]


@pytest.mark.parametrize(
    ("scripts", "expected"),
    [
        pytest.param(
            {"start": "python main.py", "lint": "ruff check ."},
            "[i] Available scripts:\n"
            "  [>] start: python main.py\n"
            "     lint: ruff check .\n"
            "\n"
            "[i] [>] = default script\n",
            id="start-is-default",
        ),
        pytest.param(
            _SCRIPTS_NO_DEFAULT,
            "[i] Available scripts:\n     build: echo building\n     test: pytest\n",
            id="no-default",
        ),
    ],
)
def test_plain_fallback_without_console(scripts, expected, monkeypatch):
    monkeypatch.setattr(f"{_MOD}.HIGHLIGHT", "")
    monkeypatch.setattr(f"{_MOD}.RESET", "")
    result = _invoke_patched(scripts, console=None)

    assert result.exit_code == 0
    assert result.output == expected


@pytest.mark.parametrize(
    ("scripts", "prints"),
    [
        pytest.param(_SCRIPTS_MULTI, 2, id="table-and-default-note"),
        pytest.param(_SCRIPTS_NO_DEFAULT, 1, id="table-only"),
    ],
)
def test_rich_console_prints_table_then_default_note(scripts, prints):
    console = MagicMock()
    result = _invoke_patched(scripts, console=console)

    assert result.exit_code == 0
    assert console.print.call_count == prints


@pytest.mark.parametrize(
    ("scripts", "default_note"),
    [
        pytest.param(_SCRIPTS_MULTI, True, id="with-start"),
        pytest.param(_SCRIPTS_NO_DEFAULT, False, id="no-start"),
    ],
)
def test_rich_failure_falls_back_to_plain_once(scripts, default_note):
    console = MagicMock()
    console.print.side_effect = Exception("rich crash")
    result = _invoke_patched(scripts, console=console)

    assert result.exit_code == 0
    assert result.output.count("Available scripts:") == 1
    assert all(name in result.output for name in scripts)
    assert ("= default script" in result.output) is default_note


def test_read_error_exits_1_with_the_error():
    result = _invoke_patched(RuntimeError("disk error"))

    assert result.exit_code == 1
    assert "[x] Error listing scripts: disk error" in result.output


@pytest.mark.parametrize(
    ("command", "shown", "hidden"),
    [
        pytest.param("cat review.prompt.md", "cat review.prompt.md", None, id="file-name"),
        pytest.param("cat docs/guide.md", "cat docs/guide.md", None, id="relative-path"),
        pytest.param(
            "llm --model gpt4o r.md", "llm --model [REDACTED] r.md", "gpt4o", id="option-value"
        ),
        pytest.param("llm --model=gpt4o", "llm --model=[REDACTED]", "gpt4o", id="option-equals"),
        pytest.param(
            "curl https://u:p@h.example/x", "curl https://h.example/[REDACTED]", "u:p", id="url"
        ),
        pytest.param("cat /etc/hosts", "cat [REDACTED]", "/etc/hosts", id="absolute-path"),
        pytest.param(
            "cat ghp_J13Sentinel0000000000000000000000", "cat [REDACTED]", "ghp_", id="gh-token"
        ),
        pytest.param(
            "cat sk-proj-AbC123dEf456GhI789", "cat [REDACTED]", "sk-proj", id="token-shaped"
        ),
        pytest.param("cat caf\u00e9.md", "cat [REDACTED]", "caf", id="non-ascii"),
        pytest.param("cat a=b", "cat [REDACTED]", "a=b", id="equals"),
        pytest.param("cat user@host", "cat [REDACTED]", "user@", id="at-sign"),
        pytest.param(
            "tool --token 2>/dev/null pw4d9x7q",
            "tool --token [REDACTED] > [REDACTED]",
            "pw4d9x7q",
            id="redirect-between-option-and-value",
        ),
    ],
)
def test_run_list_shows_only_plain_operands(command, shown, hidden):
    """#6280: a plain relative operand lists as written; anything else stays masked."""
    manifest = f"name: x\nversion: 0.0.1\nscripts:\n  s: {command!r}\n".replace("'", '"')
    result, ran = _invoke(manifest, ["--list"])
    assert result.exit_code == 0, result.output
    assert not ran
    row = next(line for line in result.output.splitlines() if "| s " in line)
    assert row.split("|")[3].strip() == shown
    if hidden is not None:
        assert hidden not in result.output
