"""SCRATCH PROOF for docs PR #7974 -- DO NOT MERGE.

On Windows, under a HOME whose path holds a space, ``apm install -g`` rewrites a
hook's relative script path to the deployed script's absolute path. This module
prints each command APM wrote and runs it the way the harness would: Claude's
``command`` under Git Bash, Copilot's ``powershell`` field under PowerShell. A path
the author quoted runs; the unquoted controls show what a space in HOME does to the
same path. Every other command string APM wrote is printed as WRITTEN-OTHER.

The written strings are printed with WRITTEN-BASH: / WRITTEN-PS: prefixes, raised
as warnings (shown in the summary on a pass) and included in every assertion.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import warnings
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.windows_compat,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I8"),
    pytest.mark.skipif(os.name != "nt", reason="Windows proof: Git Bash and PowerShell"),
]

_BASH_SCRIPT = '#!/bin/sh\necho ran > "$MARKER_DIR/{name}.txt"\n'
_PS_SCRIPT = "Set-Content -NoNewline -Path (Join-Path $env:MARKER_DIR '{name}.txt') -Value ran\n"
# case: (field, authored command, script file, script body, target whose write runs)
_CASES = {
    "bash-quoted": ("command", '"./scripts/format.sh"', "format.sh", _BASH_SCRIPT, "claude"),
    "bash-unquoted": (
        "command",
        "./scripts/format-raw.sh",
        "format-raw.sh",
        _BASH_SCRIPT,
        "claude",
    ),
    "ps-quoted": ("powershell", '& "./scripts/check.ps1"', "check.ps1", _PS_SCRIPT, "copilot"),
    "ps-unquoted": (
        "powershell",
        "& ./scripts/check-raw.ps1",
        "check-raw.ps1",
        _PS_SCRIPT,
        "copilot",
    ),
}
_KEYS = ("command", "bash", "powershell")


def _git_bash() -> str:
    git = shutil.which("git")
    candidates = [Path(git).parents[1] / "bin" / "bash.exe"] if git else []
    candidates += [Path(r"C:\Program Files\Git\bin\bash.exe")]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    pytest.skip("Git Bash not found")
    raise RuntimeError("unreachable")


def _powershell() -> str:
    found = shutil.which("pwsh") or shutil.which("powershell")
    if not found:
        pytest.skip("PowerShell not found")
    return found


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, str], dict, Path]:
    """Install the hook package with ``apm install -g`` under a HOME with a space."""
    from tests.integration.conftest import _resolve_apm_binary

    binary = _resolve_apm_binary()
    if binary is None:
        pytest.skip("No apm binary found")
    root = tmp_path_factory.mktemp("proof").resolve() / "with space"
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    assert " " in str(isolated.home), isolated.home
    package = isolated.package_root / "hookpkg"
    hooks_dir = package / ".apm" / "hooks"
    (hooks_dir / "scripts").mkdir(parents=True)
    (package / "apm.yml").write_text("name: hookpkg\nversion: 1.0.0\n", encoding="utf-8")
    handlers = []
    for field, command, script, body, _target in _CASES.values():
        handlers.append({"type": "command", field: command})
        name = script.rsplit(".", 1)[0]
        path = hooks_dir / "scripts" / script
        path.write_text(body.format(name=name), encoding="utf-8")
        path.chmod(path.stat().st_mode | 0o111)
    document = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": handlers}]}}
    (hooks_dir / "proof.json").write_text(json.dumps(document, indent=2), encoding="utf-8")

    runner = ApmLifecycleRunner((str(binary),), scenario_timeout_seconds=240)
    result = runner.run(
        ("install", "-g", str(package), "--target", "claude,copilot", "--no-policy"),
        scenario_id="windows-hook-quoting-proof",
        cwd=isolated.work_root,
        env=env,
    )
    said = f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
    print(f"INSTALL: {said}")
    assert result.returncode == 0, said
    entries: dict[str, list[dict]] = {"claude": [], "copilot": []}
    settings = isolated.home / ".claude" / "settings.json"
    text = settings.read_text(encoding="utf-8")
    print(f"WRITTEN-FILE claude {settings}: {text}")
    for group in json.loads(text)["hooks"]["PreToolUse"]:
        entries["claude"] += group.get("hooks", [])
    for path in sorted((isolated.home / ".copilot" / "hooks").glob("*.json")):
        body = path.read_text(encoding="utf-8")
        print(f"WRITTEN-FILE copilot {path}: {body}")
        for rows in json.loads(body).get("hooks", {}).values():
            entries["copilot"] += [row for row in rows if isinstance(row, dict)]
    commands: dict[str, str] = {}
    for case, (field, _command, script, _body, target) in _CASES.items():
        match = [h[field] for h in entries[target] if script in str(h.get(field, ""))]
        assert len(match) == 1, (case, target, entries)
        commands[case] = match[0]
    others = [
        f"WRITTEN-OTHER[{target}.{key}]: {handler[key]}"
        for target, rows in entries.items()
        for handler in rows
        for key in _KEYS
        if key in handler and handler[key] not in commands.values()
    ]
    if others:
        print("\n".join(others))
        warnings.warn("\n".join(others), stacklevel=1)
    marker_dir = isolated.root / "markers"
    marker_dir.mkdir()
    env["MARKER_DIR"] = str(marker_dir)
    return commands, env, marker_dir


def _run(case: str, written: tuple[dict[str, str], dict, Path]) -> tuple[str, str, bool]:
    commands, env, marker_dir = written
    command = commands[case]
    field, _command, script, _body, _target = _CASES[case]
    marker = marker_dir / f"{script.rsplit('.', 1)[0]}.txt"
    marker.unlink(missing_ok=True)
    if field == "command":
        shell = _git_bash()
        argv = [shell, "-c", command]
        prefix = "WRITTEN-BASH"
        run_env = {**env, "MARKER_DIR": env["MARKER_DIR"].replace("\\", "/")}
    else:
        shell = _powershell()
        argv = [shell, "-NoProfile", "-NonInteractive", "-Command", command]
        prefix = "WRITTEN-PS"
        run_env = env
    done = subprocess.run(
        argv, env=run_env, capture_output=True, text=True, timeout=60, check=False
    )
    ran = marker.is_file()
    report = (
        f"{prefix}[{case}]: {command}\nSHELL[{case}]: {shell}\n"
        f"RESULT[{case}]: rc={done.returncode} marker={ran}\n"
        f"STDOUT[{case}]: {done.stdout.strip()}\nSTDERR[{case}]: {done.stderr.strip()}"
    )
    print(report)
    warnings.warn(report, stacklevel=1)
    return report, str(done.returncode), ran


def test_a_quoted_bash_script_path_runs_under_git_bash(written) -> None:
    report, rc, ran = _run("bash-quoted", written)
    assert rc == "0" and ran, report


def test_a_quoted_powershell_script_path_runs_the_script(written) -> None:
    report, rc, ran = _run("ps-quoted", written)
    assert rc == "0" and ran, report


def test_control_an_unquoted_bash_script_path_fails_under_git_bash(written) -> None:
    report, rc, ran = _run("bash-unquoted", written)
    assert rc == "127" and not ran, report


def test_control_an_unquoted_powershell_script_path_fails_on_the_space(written) -> None:
    report, rc, ran = _run("ps-unquoted", written)
    assert rc != "0" or not ran, report
    assert not ran, report
