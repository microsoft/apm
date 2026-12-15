"""Contract for the shipped-entrypoint launch guard (#6295).

The guard parses each candidate test or script, so a launch is caught however
the formatter splits it or a wrapper reshapes it; prose, a written console
script and a ``uv run`` of another tool are not launches.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.checks.contracts_shipped_entrypoint_launch import (
    ALLOWED,
    RULE_ID,
)
from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-test-harness-launch")]

ROOT = Path(__file__).resolve().parents[3]
_TARGET = "tests/integration/test_tls_input_startup.py"
# Split so this module holds no launch form of its own.
_MOD = '"apm' + '_cli.cli"'
_ENTRY = "from apm_cli." + "entrypoint import main"
_PERF = "scripts/perf/measure_dotnet_skills.py"

LAUNCHES = {
    "split-argv": f'subprocess.run(\n    [\n        sys.executable,\n        "-m",\n        {_MOD},\n    ]\n)\n',
    "argv-tuple": f'COMMAND = (sys.executable, "-m", {_MOD})\n',
    "shell-string": 'subprocess.run(f"{sys.executable} -m apm' + '_cli.cli install", shell=True)\n',
    "cli-program": 'CODE = "import sys; from apm_cli.' + 'cli import main; main()"\n',
    "entry-program": f'subprocess.run([sys.executable, "-c", "{_ENTRY}; main()"])\n',
    "appended-entry": f'code = "import sys; "\ncode += "{_ENTRY}; main()"\nrun([py, "-c", code])\n',
    "variable-module": f'module = {_MOD}\nrun([py, "-m", module])\n',
    "typed-program": f'code: str = "{_ENTRY}; main()"\nrun([py, "-c", code])\n',
    "alias-main": 'run([py, "-c", "import apm_cli.' + 'cli as c; c.main()"])\n',
    "click": 'run([py, "-c", "from apm_cli.' + 'cli import cli; cli()"])\n',
    "click-main": 'code = "from apm_cli.'
    + 'cli import cli; cli.main([])"\nrun([py, "-c", code])\n',
    "click-fault": 'FAULT = "from apm_cli.' + 'cli import cli\\ncli()"\nrun((py, "-c", FAULT))\n',
    "misused-engine": 'runner = (apm_engine_command[0], "-c", code)\n',
    "runpy": f"runpy.run_module({_MOD})\n",
    "uv-project-console": 'subprocess.run(["uv", "run", "--project", str(ROOT), "a'
    + 'pm", "install", "--verbose"])\n',
    "uv-unlisted-option": 'subprocess.run(["uv", "run", "--cache-dir", str(cache), "a'
    + 'pm", "install"])\n',
    "uv-index-url": 'CMD = ["uv", "run", "--index-url", url, "a' + 'pm", "install"]\n',
    "uv-starred-flags": 'subprocess.run(["uv", "run", *UV_FLAGS, "a' + 'pm", "install"])\n',
    "dedented-alias-main": 'PROBE = textwrap.dedent("""\n    import apm_cli.'
    + 'cli as entry\n    entry.main()\n    """)\n'
    'subprocess.run((sys.executable, "-c", PROBE))\n',
    "dedented-subcommand-main": 'S = textwrap.dedent("""\n    from apm_cli.commands.'
    + 'auth import auth\n    auth.main([])\n    """)\n'
    'subprocess.run([sys.executable, "-c", S])\n',
    "dotted-main": 'run([py, "-c", "import apm_cli.' + "cli; apm_cli." + 'cli.main()"])\n',
    "renamed-main": 'run([py, "-c", "from apm_cli.' + 'cli import main as run_cli; run_cli()"])\n',
    "click-runner": 'run([py, "-c", "from apm_cli.'
    + 'cli import cli; from click.testing import CliRunner; CliRunner().invoke(cli, [])"])\n',
    "bare-console": 'import subprocess\nsubprocess.run(["a' + 'pm", "install"])\n',
    "bare-console-exe": 'from subprocess import check_output\ncheck_output(("a'
    + 'pm.exe", "--version"))\n',
}
NOT_LAUNCHES = {
    "docstring": 'def f():\n    """Never start python -m apm' + '_cli.cli here."""\n',
    "message": 'MESSAGE = "do not run python -m apm' + '_cli.cli"\n',
    "console-script": f'SCRIPT = "#!/usr/bin/python\\n{_ENTRY}\\nmain()\\n"\n',
    "aliased-import-text": 'OLD = "from apm_cli.' + 'cli import main as cli_main"\n',
    "import-only": 'code = "from apm_cli.' + 'cli import cli"\nrun([py, "-c", code])\n',
    "command-path": "script = Path(apm_engine_command[0])\n",
    "uv-other-tool": 'subprocess.run(["uv", "run", "pytest", "tests/unit"])\n',
    "uv-python-module": 'CMD = ["uv", "run", "--frozen", "python", "-m", "scripts.ci_selections"]\n',
    "uv-tool-apm-argument": 'subprocess.run(["uv", "run", "pytest", "-k", "a' + 'pm"])\n',
    "uv-with-apm-package": 'subprocess.run(["uv", "run", "--with", "a' + 'pm", "pytest"])\n',
    "launcher": 'subprocess.run([*apm_command(), "install"])\n',
    "packaged-fixture": 'subprocess.run([str(apm_binary_path), "install"])\n',
    "dedented-console-script": 'SCRIPT = textwrap.dedent("""\n#!/usr/bin/python\nfrom apm_cli.'
    + 'entrypoint import main\nmain()\n""")\n',
    "uv-prose": 'TEXT = "uv run apm install"\n',
    "dedented-non-cli-child": 'S = textwrap.dedent("""\n    from apm_cli.utils '
    + 'import realpath\n    """)\nrun([sys.executable, "-c", S])\n',
    "harness-run-apm": 'result = world.run(["a' + 'pm", "install"])\n',
    "renamed-import-only": 'run([py, "-c", "from apm_cli.' + 'cli import main as run_cli"])\n',
}
# Allowlisted probes and how many launches each holds: only the entry exempts them.
ALLOWED_PROBES = {
    "tests/integration/test_noop_hit_path_imports.py": 1,
    "tests/quality/test_promise_obligations.py": 1,
    "tests/unit/test_auth_command.py": 1,
    "tests/unit/test_cli_sigterm.py": 2,
}


def _lines(path: str, source: str) -> list[int]:
    report = run_selected_rules(ROOT, (RULE_ID,), source_overrides={path: source})
    assert report.failures == ()
    return [v.line for v in report.violations if v.rule_id == RULE_ID and v.path == path]


def _findings(snippet: str) -> list[int]:
    return _lines(_TARGET, (ROOT / _TARGET).read_text(encoding="utf-8") + snippet)


@pytest.mark.parametrize("shape", sorted(LAUNCHES))
def test_every_launch_shape_is_refused_at_its_line(shape: str) -> None:
    source_lines = (ROOT / _TARGET).read_text(encoding="utf-8").count("\n")
    lines = _findings(LAUNCHES[shape])
    assert len(lines) == 1, lines
    assert lines[0] > source_lines


@pytest.mark.parametrize("shape", sorted(NOT_LAUNCHES))
def test_prose_and_written_console_scripts_are_not_launches(shape: str) -> None:
    assert _findings(NOT_LAUNCHES[shape]) == []


@pytest.mark.parametrize("path", sorted(ALLOWED_PROBES))
def test_removing_an_allowlist_entry_makes_its_suite_a_finding(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (ROOT / path).read_text(encoding="utf-8")
    assert ALLOWED[path]
    assert _lines(path, source) == []
    monkeypatch.delitem(ALLOWED, path)
    assert len(_lines(path, source)) == ALLOWED_PROBES[path]


def test_perf_harness_cannot_start_apm_through_uv_run() -> None:
    source = (ROOT / _PERF).read_text(encoding="utf-8")
    migrated = '    cmd = [*apm_command(), "install", "--verbose"]\n'
    bypass = '    cmd = ["uv", "run", "--project", str(ROOT), "a' + 'pm", "install", "--verbose"]\n'
    assert source.count(migrated) == 1
    line = source[: source.index(migrated)].count("\n") + 1
    assert _lines(_PERF, source) == []
    assert _lines(_PERF, source.replace(migrated, bypass)) == [line]
