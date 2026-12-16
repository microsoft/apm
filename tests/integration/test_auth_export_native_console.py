"""``apm auth <host> --export`` prints the real export line, on a pipe and a native console (#6775).

The line used to reach stdout through ``sys.stdout``, where the token showed
as a ``[REDACTED]`` placeholder, so ``eval`` exported the placeholder.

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
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.utils.git_credential_shim import GitCredentialShimFactory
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

# Runs inside the new console: the CLI inherits that console as stdout and
# only its stderr goes to a file. The launcher then reads the console's
# screen buffer, so the test sees what the CLI actually printed there.
_CONSOLE_LAUNCHER = r"""
import ctypes, subprocess, sys
from ctypes import wintypes

with open(sys.argv[1], "wb") as err:
    code = subprocess.run(sys.argv[3:], stderr=err).returncode


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [(name, wintypes.SHORT) for name in ("Left", "Top", "Right", "Bottom")]


class INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", COORD),
        ("dwCursorPosition", COORD),
        ("wAttributes", wintypes.WORD),
        ("srWindow", SMALL_RECT),
        ("dwMaximumWindowSize", COORD),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
kernel32.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(INFO)]
kernel32.ReadConsoleOutputCharacterW.argtypes = [
    wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, COORD, ctypes.POINTER(wintypes.DWORD),
]
screen = kernel32.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
info = INFO()
kernel32.GetConsoleScreenBufferInfo(screen, ctypes.byref(info))
cells = info.dwSize.X * (info.dwCursorPosition.Y + 1)
text = ctypes.create_unicode_buffer(cells + 1)
read = wintypes.DWORD()
kernel32.ReadConsoleOutputCharacterW(screen, text, cells, COORD(0, 0), ctypes.byref(read))
rows = [text.value[i : i + info.dwSize.X].rstrip() for i in range(0, read.value, info.dwSize.X)]
with open(sys.argv[2], "w", encoding="utf-8") as out:
    out.write("\n".join(rows))
sys.exit(code)
"""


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
) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """Run the CLI on a native console; return the run, its stderr file and console text file."""
    run = len(list(tmp_path.glob("stderr-*")))
    err, screen = tmp_path / f"stderr-{run}.txt", tmp_path / f"console-{run}.txt"
    proc = subprocess.run(
        (sys.executable, "-c", _CONSOLE_LAUNCHER, str(err), str(screen), str(binary), *args),
        cwd=tmp_path,
        env=env,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        timeout=120,
        check=False,
    )
    return proc, err, screen


def test_export_writes_only_the_export_line_to_a_pipe(tmp_path: Path, apm_binary_path: Path):
    result = subprocess.run(
        (str(apm_binary_path), "auth", "gitlab.com", "--export"),
        cwd=tmp_path,
        env=_env(tmp_path),
        capture_output=True,
        timeout=120,
        check=False,
    )

    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 0, stderr
    assert result.stdout == (_EXPORT_LINE + "\n").encode()
    assert "using credential from GITLAB_APM_PAT" in stderr
    assert _TOKEN not in stderr  # the export line is the one place the value appears


def test_export_prints_a_helper_credential_of_no_known_shape(tmp_path: Path, apm_binary_path: Path):
    """The shipped CLI prints the real helper credential on stdout, and only there."""
    token = "zq7-plain-helper-credential-6775"
    env = _env(tmp_path)
    env.pop("GITLAB_APM_PAT")
    shim = GitCredentialShimFactory(tmp_path / "shim").create(
        base_env=env, real_git=Path(shutil.which("git")), remote_map={}, credential=token
    )

    result = subprocess.run(
        (str(apm_binary_path), "auth", "gitlab.com", "--export"),
        cwd=tmp_path,
        env=shim.environment,
        capture_output=True,
        timeout=120,
        check=False,
    )

    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 0, stderr
    assert result.stdout == f"export GITLAB_APM_PAT='{token}'\n".encode()
    assert "using credential from git-credential-fill" in stderr
    assert token not in stderr


def test_export_writes_only_the_export_line_to_a_redirected_file(
    tmp_path: Path, apm_binary_path: Path
):
    out = tmp_path / "export.txt"
    with out.open("wb") as stdout:
        result = subprocess.run(
            (str(apm_binary_path), "auth", "gitlab.com", "--export"),
            cwd=tmp_path,
            env=_env(tmp_path),
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=120,
            check=False,
        )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert out.read_bytes() == (_EXPORT_LINE + "\n").encode()
    assert _TOKEN.encode() not in result.stderr


def _bash() -> str | None:
    """Git Bash on Windows (never WSL's bash.exe); the system bash elsewhere."""
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")
    bash = Path(git).resolve().parents[1] / "bin" / "bash.exe" if git else None
    return str(bash) if bash is not None and bash.is_file() else None


def test_eval_of_the_export_line_sets_the_exact_credential(tmp_path: Path, apm_binary_path: Path):
    """``eval "$(apm auth <host> --export)"`` in bash, Git Bash on Windows."""
    bash = _bash()
    if bash is None:
        pytest.skip("no Git Bash / bash on this host")
    env = {**_env(tmp_path), "APM_BIN": str(apm_binary_path).replace("\\", "/")}
    env.pop("GITLAB_APM_PAT")
    env["APM_TEST_EXPECTED"] = _TOKEN
    script = (
        'eval "$(GITLAB_APM_PAT="$APM_TEST_EXPECTED" "$APM_BIN" auth gitlab.com --export)"'
        ' && printf "%s" "$GITLAB_APM_PAT"'
    )

    result = subprocess.run(
        (bash, "-c", script),
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == _TOKEN.encode()
    assert _TOKEN.encode() not in result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="a native Windows console is Windows-only")
def test_export_prints_its_line_on_a_native_windows_console(tmp_path: Path, apm_binary_path: Path):
    env = _env(tmp_path)

    # Control: the same resolution without --export never re-points fd 1.
    control, control_err, _ = _on_native_console(
        apm_binary_path, ("auth", "gitlab.com"), tmp_path, env
    )
    assert control.returncode == 0, control_err.read_text(encoding="utf-8", errors="replace")

    proc, err_file, screen_file = _on_native_console(
        apm_binary_path, ("auth", "gitlab.com", "--export"), tmp_path, env
    )

    err = err_file.read_text(encoding="utf-8", errors="replace")
    assert "Windows error" not in err, err
    assert proc.returncode == 0, err
    assert "using credential from GITLAB_APM_PAT" in err
    assert _TOKEN not in err
    console = screen_file.read_text(encoding="utf-8")
    assert _EXPORT_LINE in console.splitlines(), console
