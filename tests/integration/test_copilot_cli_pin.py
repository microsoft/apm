"""CI runs exactly the pinned Copilot CLI.

`apm runtime setup copilot --version X` installs X, and the CI check accepts
only the pinned version (never a newer build the launcher re-execs from its
cache, a missing platform package, or no version).
"""

from __future__ import annotations

import ast
import os
import shlex
import shutil
import signal
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-runtime-descriptors", "P-OWN-ci-validation-topology"),
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
]

ROOT = Path(__file__).parents[2]
CHECK = ROOT / ".github/scripts/ci/check_copilot_cli_version.sh"
SETUP = ROOT / "scripts/runtime/setup-copilot.sh"


def _check(pin: str, output: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(CHECK), pin, output],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("output", ["GitHub Copilot CLI 1.0.122.", "v1.0.122"])
def test_the_pinned_version_is_accepted(output: str) -> None:
    result = _check("1.0.122", output)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "output",
    [
        # What run 49550149813 printed after installing the 1.0.122 pin: the
        # launcher re-exec'd a newer cached build.
        "GitHub Copilot CLI 1.0.127.",
        "GitHub Copilot CLI 1.0.1220",
        "GitHub Copilot CLI 11.0.122",
        "GitHub Copilot CLI 1.0.122-rc.1",
        "GitHub Copilot CLI 1.0.122.1",
        # #6732 review: the pin must be the whole token, not a build suffix.
        "2.0.0-1.0.122",
        "2.0.0+1.0.122.",
        "x1.0.122",
        "GitHub Copilot CLI: no platform package found. Reinstall with "
        "`npm install -g @github/copilot` to fetch the package for your platform.",
        "",
    ],
)
def test_any_other_output_is_rejected_with_the_reason(output: str) -> None:
    result = _check("1.0.122", output)
    assert result.returncode == 1
    assert "1.0.122" in result.stderr or "no platform package" in result.stderr


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _cmd_stub(bin_dir: Path, name: str, body: str) -> None:
    """A Windows-executable twin of a stub (``name.cmd``); pwsh on Windows runs it."""
    (bin_dir / f"{name}.cmd").write_text(f"@echo off\r\n{body}\r\n", encoding="ascii")


def _pwsh_cell(test):
    """A cell that runs pwsh: skipped without pwsh, and never beside another pwsh cell.

    CI runs ``--dist loadgroup``, so the group keeps these cells on one worker. On
    linux arm64 one pwsh died of SIGSEGV at cold start, before setup-copilot.ps1
    printed anything, while two other workers cold-started pwsh for this module
    (build-release run 49972804739; PowerShell/PowerShell#28119).
    """
    test = pytest.mark.xdist_group(name="copilot_pin_pwsh")(test)
    return pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs pwsh")(test)


def _run_pwsh(argv: list[str], env: dict[str, str] | None = None):
    """Run ``pwsh -NoProfile`` with *argv*; a pwsh killed by a signal fails as a crash.

    Such a process never reached the script's verdict, so its exit code is no
    refusal and no acceptance; reporting it as one hides the interpreter crash.
    """
    pwsh = shutil.which("pwsh")
    assert pwsh is not None
    result = subprocess.run(
        [pwsh, "-NoProfile", *argv], capture_output=True, text=True, env=env, check=False
    )
    if result.returncode < 0:
        number = -result.returncode
        try:
            name = signal.Signals(number).name
        except ValueError:  # a real-time signal (SIGRTMIN+n) has no Signals member
            name = str(number)
        pytest.fail(
            f"pwsh died of {name} before the script's verdict, an interpreter crash "
            f"(stdout={result.stdout!r}, stderr={result.stderr!r})",
            pytrace=False,
        )
    return result


def _pwsh_run(bin_dir: Path, args: list[str], env: dict[str, str]):
    """Run pwsh with PATH isolated to the stubs (plus System32 on Windows for cmd.exe)."""
    if os.name == "nt":
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        env = {**env, "PATH": f"{bin_dir}{os.pathsep}{system}"}
    return _run_pwsh(["-File", *args], env)


def _setup(tmp_path: Path, args: list[str]) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run setup-copilot.sh with stub node/npm/copilot; return the npm install log path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "npm-install.txt"
    _stub(bin_dir, "node", 'echo "v22.0.0"')
    _stub(
        bin_dir,
        "npm",
        f'if [ "$1" = "--version" ]; then echo 10.0.0; else echo "$@" >> "{record}"; fi',
    )
    # A twin of npm: the CLI reports the exact version npm was asked to install.
    _stub(
        bin_dir,
        "copilot",
        f'v=$(grep -o "@github/copilot@[0-9][^ ]*" "{record}" 2>/dev/null | tail -1)\n'
        'echo "GitHub Copilot CLI ${v#@github/copilot@}."',
    )
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(SETUP), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result, record


@pytest.mark.parametrize(
    ("args", "installed"),
    [
        (["1.0.122", "--vanilla"], "@github/copilot@1.0.122"),
        (["1.0.114-0", "--vanilla"], "@github/copilot@1.0.114-0"),
        (["latest", "--vanilla"], "@github/copilot@latest"),
        # Negative control: no --version keeps the user default, npm latest.
        (["--vanilla"], "@github/copilot"),
    ],
)
def test_runtime_setup_installs_the_requested_copilot_version(
    tmp_path: Path, args: list[str], installed: str
) -> None:
    result, record = _setup(tmp_path, args)

    assert result.returncode == 0, result.stdout + result.stderr
    assert record.read_text(encoding="utf-8").split() == ["install", "-g", installed]


@pytest.mark.parametrize(
    "version",
    [
        "npm:other-pkg",
        "file:../evil",
        "git+https://example.com/x.git",
        "../path",
        "1.0.122;id",
        "-1",
    ],
)
def test_runtime_setup_refuses_a_version_that_is_not_a_version(
    tmp_path: Path, version: str
) -> None:
    result, record = _setup(tmp_path, [version, "--vanilla"])

    assert result.returncode == 1
    assert "Invalid Copilot CLI version" in result.stdout + result.stderr
    assert not record.exists()


@pytest.mark.windows_compat
@_pwsh_cell
@pytest.mark.parametrize("version", ["npm:other-pkg", "file:../evil", "../path"])
def test_windows_runtime_setup_refuses_a_version_that_is_not_a_version(
    tmp_path: Path, version: str
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "npm-install.txt"
    _stub(bin_dir, "npm", f'echo "$@" >> "{record}"')
    _cmd_stub(bin_dir, "npm", f'echo %* >> "{record}"')
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

    script = str(ROOT / "scripts/runtime/setup-copilot.ps1")
    result = _pwsh_run(bin_dir, [script, "-Version", version, "-Vanilla"], env)

    assert result.returncode == 1
    assert "Invalid Copilot CLI version" in result.stdout + result.stderr
    assert not record.exists()


def _old_cli_world(tmp_path: Path, *, npm_exit: int) -> tuple[Path, dict[str, str]]:
    """Stubs with an older Copilot CLI already on PATH and a stub npm: (bin_dir, env)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "node", 'echo "v22.0.0"')
    _stub(bin_dir, "npm", f'if [ "$1" = "--version" ]; then echo 10.0.0; else exit {npm_exit}; fi')
    _stub(bin_dir, "copilot", 'echo "GitHub Copilot CLI 1.0.100."')
    _cmd_stub(bin_dir, "node", "echo v22.0.0")
    _cmd_stub(
        bin_dir, "npm", f'if "%1"=="--version" (echo 10.0.0& exit /b 0)\r\nexit /b {npm_exit}'
    )
    _cmd_stub(bin_dir, "copilot", "echo GitHub Copilot CLI 1.0.100.")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    return bin_dir, env


@pytest.mark.parametrize("version", ["1.0.122", "1.0.10"])
def test_an_older_cli_left_in_place_is_no_success(tmp_path: Path, version: str) -> None:
    """#6585: an exact --version must be what the installed CLI reports, word for word."""
    _bin_dir, env = _old_cli_world(tmp_path, npm_exit=0)
    argv = ["bash", str(SETUP), version, "--vanilla"]
    result = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert f"not the requested version {version}" in output, output
    assert "installed successfully" not in output, output


@pytest.mark.windows_compat
@_pwsh_cell
@pytest.mark.parametrize("npm_exit", [1, 0], ids=["npm-fails", "npm-leaves-old-cli"])
def test_windows_setup_never_credits_an_older_cli(tmp_path: Path, npm_exit: int) -> None:
    """#6585 review: a failed versioned npm install, or one that leaves an older CLI,
    exits 1 naming the requested version instead of reporting success."""
    bin_dir, env = _old_cli_world(tmp_path, npm_exit=npm_exit)
    script = str(ROOT / "scripts/runtime/setup-copilot.ps1")
    result = _pwsh_run(bin_dir, [script, "-Version", "1.0.122", "-Vanilla"], env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "1.0.122" in output, output
    assert "installed successfully" not in output, output


@pytest.mark.parametrize(
    ("reported", "ok"),
    [("startup warning\nGitHub Copilot CLI 1.0.122.", True), ("startup warning\n1.0.121", False)],
    ids=["warning-then-version", "warning-then-wrong-version"],
)
def test_a_version_printed_after_a_startup_line_is_found(
    tmp_path: Path, reported: str, ok: bool
) -> None:
    """#6585 review: every line of the --version output is read, not only the first."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "node", 'echo "v22.0.0"')
    _stub(bin_dir, "npm", 'if [ "$1" = "--version" ]; then echo 10.0.0; fi')
    _stub(bin_dir, "copilot", f"printf '%s\\n' {shlex.quote(reported)}")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }

    result = subprocess.run(
        ["bash", str(SETUP), "1.0.122", "--vanilla"], capture_output=True, text=True, env=env
    )

    output = result.stdout + result.stderr
    assert (result.returncode == 0) is ok, output
    assert ("installed successfully" in output) is ok, output


# One list for both pin checks: CI's bash check and the Windows integration
# script's PowerShell check accept and reject exactly the same outputs.
_PIN_CASES = {
    "GitHub Copilot CLI 1.0.122.": True,
    "v1.0.122": True,
    "startup warning\nGitHub Copilot CLI 1.0.122.": True,
    "GitHub Copilot CLI 1.0.127.": False,
    "GitHub Copilot CLI 1.0.122-rc.1": False,
    "GitHub Copilot CLI 1.0.122.1": False,
    "2.0.0-1.0.122": False,
    "2.0.0+1.0.122.": False,
    "x1.0.122": False,
}


def test_the_bash_pin_check_accepts_the_pin_only_as_a_whole_token() -> None:
    verdicts = {output: _check("1.0.122", output).returncode == 0 for output in _PIN_CASES}
    assert verdicts == _PIN_CASES


@pytest.mark.windows_compat
@_pwsh_cell
def test_the_windows_integration_pin_check_agrees_with_the_bash_check() -> None:
    """#6733 review: test-integration.ps1's own pin pattern, run as written, accepts
    and rejects the same outputs as check_copilot_cli_version.sh."""
    script = (ROOT / "scripts/windows/test-integration.ps1").read_text(encoding="utf-8")
    (line,) = [
        row.strip() for row in script.splitlines() if row.strip().startswith("$pinPattern =")
    ]

    def quoted(text: str) -> str:
        return "'" + text.replace("'", "''").replace("\n", "' + \"`n\" + '") + "'"

    probes = "; ".join(
        f"if (({quoted(output)}) -match $pinPattern) {{ 'T' }} else {{ 'F' }}"
        for output in _PIN_CASES
    )
    result = _run_pwsh(
        ["-NonInteractive", "-Command", f"$copilotPin = '1.0.122'; {line}; {probes}"]
    )
    assert result.returncode == 0, result.stderr
    verdicts = dict(zip(_PIN_CASES, (row == "T" for row in result.stdout.split()), strict=True))
    assert verdicts == _PIN_CASES


@pytest.mark.skipif(os.name == "nt", reason="a POSIX stub pwsh that kills itself")
@pytest.mark.parametrize(
    ("body", "crash"), [("kill -SEGV $$", "SIGSEGV"), ("kill -ABRT $$", "SIGABRT"), ("exit 1", "")]
)
def test_a_pwsh_killed_by_a_signal_fails_as_an_interpreter_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, crash: str
) -> None:
    """Build-release run 49972804739: pwsh died of SIGSEGV before setup-copilot.ps1
    printed anything, and the cell read the -11 as the script's exit code."""
    calls = tmp_path / "calls"
    _stub(tmp_path, "pwsh", f'echo started >> "{calls}"\n{body}')
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    if not crash:  # negative control: an exit code is the script's verdict
        assert _run_pwsh(["-File", "setup-copilot.ps1"]).returncode == 1
        assert calls.read_text(encoding="utf-8").splitlines() == ["started"]
        return
    with pytest.raises(pytest.fail.Exception) as failure:
        _run_pwsh(["-File", "setup-copilot.ps1"])
    assert str(failure.value).startswith(
        f"pwsh died of {crash} before the script's verdict, an interpreter crash"
    )
    # Not retried: the crash is reported from the one pwsh that died.
    assert calls.read_text(encoding="utf-8").splitlines() == ["started"]


def test_a_real_time_signal_is_named_by_its_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``signal.Signals`` has no member for SIGRTMIN+n; the crash still names it."""
    if not hasattr(signal, "SIGRTMIN"):
        pytest.skip("no real-time signals on this platform")
    number = signal.SIGRTMIN + 1
    _stub(tmp_path, "pwsh", f"kill -{int(number)} $$")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(pytest.fail.Exception) as failure:
        _run_pwsh(["-File", "setup-copilot.ps1"])
    assert str(failure.value).startswith(f"pwsh died of {int(number)} before the script's verdict")


# The stub cell starts a fake pwsh; _pwsh_cell names it only to find the real one.
_STUB_PWSH_CELLS = frozenset(
    {
        "test_a_pwsh_killed_by_a_signal_fails_as_an_interpreter_crash",
        "test_a_real_time_signal_is_named_by_its_number",
    }
)
_NAMES_PWSH = frozenset({"_run_pwsh", "_pwsh_cell"})


def _module_functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _body_nodes(function: ast.FunctionDef) -> list[ast.AST]:
    """Every node of *function*'s body; its decorators (``@_pwsh_cell``) are not its code."""
    return [node for statement in function.body for node in ast.walk(statement)]


def _cells_that_start_pwsh(functions: dict[str, ast.FunctionDef]) -> set[str]:
    """Test cells whose body reaches ``_run_pwsh`` through module functions."""
    calls = {
        name: {
            node.func.id
            for node in _body_nodes(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        for name, function in functions.items()
    }
    reach = {"_run_pwsh"}
    while grown := {name for name, called in calls.items() if called & reach} - reach:
        reach |= grown
    return {name for name in reach if name.startswith("test_")} - _STUB_PWSH_CELLS


def _finds_or_runs_pwsh(node: ast.AST) -> bool:
    """``which("pwsh")``, or ``"pwsh"`` as an argv element: a way to start it."""
    if isinstance(node, ast.Call):
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        args = node.args
    elif isinstance(node, (ast.List, ast.Tuple)):
        name, args = "argv", node.elts
    else:
        return False
    named = any(isinstance(arg, ast.Constant) and arg.value == "pwsh" for arg in args)
    return named and name in ("which", "argv")


def test_every_cell_that_runs_pwsh_runs_one_at_a_time() -> None:
    """Each cell that starts pwsh, directly or through a helper, carries the module's
    xdist group (see _pwsh_cell); and only _run_pwsh starts it."""
    source = Path(__file__).read_text(encoding="utf-8")
    functions = _module_functions(ast.parse(source))
    stray = sorted(
        name
        for name, function in functions.items()
        if name not in _NAMES_PWSH
        and any(_finds_or_runs_pwsh(node) for node in _body_nodes(function))
    )
    assert stray == [], f"{stray} start pwsh outside _run_pwsh"
    runs_pwsh = _cells_that_start_pwsh(functions)
    assert runs_pwsh, "no cell starts pwsh; the check would pass vacuously"
    ungrouped = sorted(
        name
        for name in runs_pwsh
        if not any(
            mark.name == "xdist_group" and mark.kwargs.get("name") == "copilot_pin_pwsh"
            for mark in getattr(globals()[name], "pytestmark", [])
        )
    )
    assert ungrouped == []
