"""The shared launcher resolves the shipped ``apm`` command and fails closed (#6295)."""

from __future__ import annotations

import json
import os
import sys
import sysconfig
from pathlib import Path

import pytest

from tests.utils.apm_launcher import (
    SHIPPED_ENTRY,
    LauncherError,
    apm_command,
    assert_entered,
    guarded_env,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-test-harness-launch")]

_SCRIPT = Path(sysconfig.get_path("scripts")) / ("apm.exe" if os.name == "nt" else "apm")


def _executable(path: Path) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_the_environments_console_script_is_the_default() -> None:
    command = apm_command(env={})

    assert command == (str(_SCRIPT),)
    assert Path(command[0]).is_file()
    assert "-m" not in command


def test_a_packaged_binary_wins_unless_a_python_child_is_needed(tmp_path: Path) -> None:
    binary = _executable(tmp_path / "apm")
    env = {"APM_BINARY_PATH": str(binary)}

    assert apm_command(env=env) == (str(binary.resolve()),)
    assert apm_command(env=env, instrumented=True) == (str(_SCRIPT),)


@pytest.mark.parametrize(
    "env",
    [
        {"APM_BINARY_PATH": "/nonexistent/apm"},
        {"APM_BINARY_PATH": ""},
        {"APM_TEST_VENV": "/nonexistent/venv"},
        {"APM_TEST_VENV": ""},
    ],
    ids=["missing-binary", "empty-binary", "missing-venv", "empty-venv"],
)
def test_a_named_but_unusable_apm_fails_closed(env: dict[str, str]) -> None:
    with pytest.raises(LauncherError) as raised:
        apm_command(env=env)

    assert "apm_cli.cli" not in str(raised.value)


def test_an_explicit_venv_is_judged_by_its_own_interpreter() -> None:
    venv = Path(sys.prefix)

    command = apm_command(venv=venv, env={"APM_BINARY_PATH": "/nonexistent/apm"})

    assert command == (str(_SCRIPT),)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX stand-in interpreter")
def test_a_venv_whose_apm_is_not_the_shipped_entry_is_refused(tmp_path: Path) -> None:
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    _executable(bin_dir / "apm")
    (bin_dir / "python").write_text("#!/bin/sh\necho apm_cli.cli:main\n", encoding="utf-8")
    (bin_dir / "python").chmod(0o755)

    with pytest.raises(LauncherError) as raised:
        apm_command(venv=tmp_path / "venv")

    assert SHIPPED_ENTRY in str(raised.value)
    assert "apm_cli.cli:main" in str(raised.value)


def test_the_guard_goes_first_on_pythonpath_and_names_the_log(tmp_path: Path) -> None:
    log = tmp_path / "entries.jsonl"

    env = guarded_env({"PYTHONPATH": "/counters"}, entry_log=log)

    first, rest = env["PYTHONPATH"].split(os.pathsep, 1)
    assert Path(first, "sitecustomize.py").is_file()
    assert rest == "/counters"
    assert env["APM_TEST_ENTRY_GUARD"] == "1"
    assert env["APM_TEST_ENTRY_LOG"] == str(log)
    assert guarded_env(env) == env


@pytest.mark.skipif(os.name == "nt", reason="POSIX execute permissions")
def test_a_non_executable_explicit_bench_command_is_not_an_apm(tmp_path: Path) -> None:
    from tests.benchmarks.journeys import resolve_apm

    path = tmp_path / "apm"
    path.write_text("not executable", encoding="ascii")
    with pytest.raises(SystemExit, match="no fallback"):
        resolve_apm(str(path))
    path.chmod(0o755)
    assert resolve_apm(str(path)) == [str(path.resolve())]


def test_entry_receipts_must_exist_and_all_be_entered(tmp_path: Path) -> None:
    log = tmp_path / "entries.jsonl"

    with pytest.raises(AssertionError, match="no entry receipt"):
        assert_entered(log)
    log.write_text(json.dumps({"entered": True, "pid": 1}) + "\n", encoding="utf-8")
    assert assert_entered(log) == 1
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"entered": False, "pid": 2, "via": "apm_cli.cli"}) + "\n")
    with pytest.raises(AssertionError, match=r"without apm_cli\.entrypoint\.main"):
        assert_entered(log)


def test_instrumented_bench_selects_only_a_console_script(tmp_path: Path, monkeypatch) -> None:
    from tests.benchmarks.journeys import resolve_apm

    binary = _executable(tmp_path / "apm")
    monkeypatch.delenv("APM_TEST_VENV", raising=False)
    monkeypatch.setenv("APM_BINARY_PATH", str(binary))
    assert resolve_apm(None, instrumented=True) == [str(_SCRIPT)]
    assert resolve_apm(str(_SCRIPT), instrumented=True) == [str(_SCRIPT)]
    with pytest.raises(SystemExit, match="no fallback"):
        resolve_apm(str(binary), instrumented=True)
