"""``apm auth <host> --export`` prints its line on a native Windows console (#6775).

``--export`` points fd 1 at stderr while the flow runs, so inherited-fd
chatter never reaches ``eval``, then restores fd 1 and echoes the export line.
On Windows, ``os.dup2`` onto fd 1 also replaces the process's standard output
handle and closes the old one. A console writer that captured the old handle
(Click's ``_winconsole`` takes ``GetStdHandle`` once, at import) then fails
with ``Windows error 6`` (ERROR_INVALID_HANDLE). A pipe (CI, Git Bash/mintty)
never takes the console path, so the native-console cell gives the CLI a real
console of its own (``CREATE_NEW_CONSOLE``) with only stderr captured to a file.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-DOC-auth-export-line"),
]

_TOKEN = "glpat-fake-export-console-6775"
_EXPORT_LINE = f"export GITLAB_APM_PAT='{_TOKEN}'"

# Runs inside the new console: the CLI inherits that console as stdout, and
# only its stderr goes to a file the test can read.
_CONSOLE_LAUNCHER = (
    "import subprocess, sys\n"
    "with open(sys.argv[1], 'wb') as err:\n"
    "    sys.exit(subprocess.run(sys.argv[2:], stderr=err).returncode)\n"
)


def _env(tmp_path: Path) -> dict[str, str]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in ("GITLAB_TOKEN", "GITLAB_APM_PAT", "GITLAB_HOST", "APM_GITLAB_HOSTS"):
        env.pop(name, None)
    env["GITLAB_APM_PAT"] = _TOKEN
    env["APM_DEBUG"] = "1"
    return env


def _on_native_console(
    binary: Path, args: tuple[str, ...], tmp_path: Path, env: dict[str, str]
) -> tuple[int, str]:
    """Run the CLI with a native console as stdout; return its exit code and stderr."""
    err = tmp_path / f"stderr-{len(list(tmp_path.glob('stderr-*')))}.txt"
    proc = subprocess.run(
        (sys.executable, "-c", _CONSOLE_LAUNCHER, str(err), str(binary), *args),
        cwd=tmp_path,
        env=env,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        timeout=120,
        check=False,
    )
    return proc.returncode, err.read_text(encoding="utf-8", errors="replace")


def test_export_writes_only_the_export_line_to_a_pipe(tmp_path: Path, apm_binary_path: Path):
    result = subprocess.run(
        (str(apm_binary_path), "auth", "gitlab.com", "--export"),
        cwd=tmp_path,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == _EXPORT_LINE + "\n"
    assert "using credential from GITLAB_APM_PAT" in result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="a native Windows console is Windows-only")
def test_export_succeeds_on_a_native_windows_console(tmp_path: Path, apm_binary_path: Path):
    env = _env(tmp_path)

    # Control: the same resolution without --export never touches fd 1.
    control_code, control_err = _on_native_console(
        apm_binary_path, ("auth", "gitlab.com"), tmp_path, env
    )
    assert control_code == 0, control_err

    code, err = _on_native_console(
        apm_binary_path, ("auth", "gitlab.com", "--export"), tmp_path, env
    )

    assert "Windows error" not in err, err
    assert code == 0, err
    assert "using credential from GITLAB_APM_PAT" in err
