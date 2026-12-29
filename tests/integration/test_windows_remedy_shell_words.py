"""Check rendered remedy words at the Windows shell-to-argv boundary."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.install.manifest_journal import shell_words

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
    pytest.mark.windows_compat,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows shells"),
]

_LITERAL = ["./100%/demo", "./a$/demo", "./a!b/demo", "./my docs/demo"]
_POWERSHELL_EXPANSION = ["./$APM_QUOTE_TEST/demo", "./a`b/demo", "./$(1)/demo", "./$::/demo"]
_CMD_EXPANSION = ["./%APM_QUOTE_TEST%/demo", "./%APM_QUOTE_TEST:~1%/demo"]


@pytest.mark.parametrize(
    "shell",
    [
        "cmd.exe",
        "powershell.exe",
        pytest.param(
            "pwsh.exe",
            marks=pytest.mark.skipif(
                shutil.which("pwsh.exe") is None, reason="PowerShell 7 absent"
            ),
        ),
    ],
)
def test_printed_words_reach_windows_argv(shell: str, tmp_path: Path) -> None:
    """Each shell passes literal words through and receives one placeholder per unsafe word."""
    script = tmp_path / "argv.py"
    script.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="ascii")
    env = dict(os.environ, APM_QUOTE_TEST="expanded", APM_QUOTE_PYTHON=sys.executable)
    words = shell_words([*_LITERAL, *_POWERSHELL_EXPANSION, *_CMD_EXPANSION])
    command: str | list[str]
    if shell == "cmd.exe":
        # Pass the command text through CreateProcess without Python re-quoting it as argv.
        command = f'{shell} /d /v:off /s /c ""%APM_QUOTE_PYTHON%" argv.py {words}"'
    else:
        source = f"$APM_QUOTE_TEST = $env:APM_QUOTE_TEST; & $env:APM_QUOTE_PYTHON argv.py {words}"
        encoded = base64.b64encode(source.encode("utf-16le")).decode("ascii")
        command = [shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]

    result = subprocess.run(
        command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == _LITERAL + ["<path>"] * (
        len(_POWERSHELL_EXPANSION) + len(_CMD_EXPANSION)
    )
