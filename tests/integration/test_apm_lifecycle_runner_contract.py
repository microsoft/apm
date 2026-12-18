from __future__ import annotations

import inspect
import os
import select
import signal
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from tests.utils import apm_lifecycle_runner
from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.lifecycle_evidence import OutputOracleError


def test_runner_executes_injected_apm_binary(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("--help",),
        cwd=tmp_path,
        env=os.environ,
    )

    assert result.command == (str(apm_binary_path), "--help")
    assert result.returncode == 0
    assert "Usage: apm [OPTIONS] COMMAND [ARGS]..." in result.stdout
    assert "Agent Package Manager (APM)" in result.stdout
    assert result.cwd == tmp_path


def test_runner_requires_explicit_command() -> None:
    command = inspect.signature(ApmLifecycleRunner).parameters["command"]

    assert command.default is inspect.Parameter.empty


def test_runner_passes_explicit_cwd_and_environment(tmp_path: Path) -> None:
    parent_cwd = Path.cwd()
    parent_environment = dict(os.environ)
    runner = ApmLifecycleRunner(
        (
            sys.executable,
            "-c",
            (
                "import os, pathlib, sys; "
                "pathlib.Path('observed.txt').write_text(os.environ['OBSERVED']); "
                "print('captured stdout'); "
                "print('captured stderr', file=sys.stderr)"
            ),
        )
    )

    result = runner.run(
        (),
        cwd=tmp_path,
        env={**parent_environment, "OBSERVED": "isolated"},
    )

    assert result.returncode == 0
    assert result.stdout == "captured stdout\n"
    assert result.stderr == "captured stderr\n"
    assert (tmp_path / "observed.txt").read_text(encoding="utf-8") == "isolated"
    assert Path.cwd() == parent_cwd
    assert dict(os.environ) == parent_environment


def test_runner_raises_when_configured_timeout_expires(tmp_path: Path) -> None:
    command = (
        sys.executable,
        "-c",
        (
            "import sys, time; "
            "print('before-timeout', flush=True); "
            "print('timeout-stderr', file=sys.stderr, flush=True); "
            "time.sleep(10)"
        ),
    )
    runner = ApmLifecycleRunner(command, timeout_seconds=1.0)

    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        runner.run(
            (),
            scenario_id="single-timeout",
            cwd=tmp_path,
            env=os.environ,
        )

    assert exc_info.value.cmd == command
    assert exc_info.value.timeout == 1.0
    assert str(exc_info.value) == (
        "scenario='single-timeout'\n"
        f"cwd={str(tmp_path)!r}\n"
        f"command={command!r}\n"
        "budget_seconds=1.0\n"
        "stdout='before-timeout\\n'\n"
        "stderr='timeout-stderr\\n'"
    )


def test_run_sequence_enforces_one_scenario_deadline(tmp_path: Path) -> None:
    runner = ApmLifecycleRunner(
        (sys.executable, "-c", "import time; time.sleep(2.0)"),
        timeout_seconds=1.0,
        scenario_timeout_seconds=0.5,
    )

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        runner.run_sequence(
            ((), ()),
            expected_returncodes=(0, 0),
            scenario_id="bounded-sequence",
            cwd=tmp_path,
            env=os.environ,
        )

    assert time.monotonic() - started < 2.0
    assert 0 < exc_info.value.timeout < 1.0
    message = str(exc_info.value)
    assert "scenario='bounded-sequence'" in message
    assert f"cwd={str(tmp_path)!r}" in message
    assert "command=" in message
    assert "budget_seconds=0.5" in message
    assert "stdout=" in message
    assert "stderr=" in message


def test_expired_scenario_deadline_reports_context_before_spawn(
    tmp_path: Path,
    apm_binary_path: Path,
) -> None:
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),),
        scenario_timeout_seconds=0,
    )

    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        runner.run_sequence(
            (("--help",),),
            expected_returncodes=(0,),
            scenario_id="already-expired",
            cwd=tmp_path,
            env=os.environ,
        )

    assert str(exc_info.value) == (
        "scenario='already-expired'\n"
        f"cwd={str(tmp_path)!r}\n"
        f"command={(str(apm_binary_path), '--help')!r}\n"
        "budget_seconds=0\n"
        "stdout=''\n"
        "stderr=''"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group assertion")
@pytest.mark.parametrize("startup_delay", [0.0, 0.6], ids=["normal-start", "slow-start"])
def test_timeout_terminates_descendant_process_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    startup_delay: float,
) -> None:
    script = (
        "import subprocess, sys, time; "
        f"time.sleep({startup_delay!r}); "
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(60)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print(child.pid, flush=True); "
        "time.sleep(60)"
    )
    runner = ApmLifecycleRunner(
        (sys.executable, "-c", script),
        timeout_seconds=0.3,
    )

    communicate = subprocess.Popen.communicate
    descendant_pid: int | None = None
    process: subprocess.Popen[str] | None = None

    def communicate_after_ready(
        child: subprocess.Popen[str],
        input: str | None = None,
        timeout: float | None = None,
    ) -> tuple[str, str]:
        nonlocal descendant_pid, process
        process = child
        if timeout is not None:
            # Startup is setup, not the timeout under test. Exercise the real
            # communicate deadline only after a live descendant exists.
            assert child.stdout is not None
            ready, _, _ = select.select([child.stdout], [], [], 10.0)
            assert ready, "process tree did not become ready within 10 seconds"
            readiness = os.read(child.stdout.fileno(), 64)
            assert readiness.endswith(b"\n"), "child exited or sent an incomplete readiness PID"
            descendant_pid = int(readiness)
            os.kill(descendant_pid, 0)
        return communicate(child, input=input, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate_after_ready)
    try:
        with pytest.raises(subprocess.TimeoutExpired) as exc_info:
            runner.run((), cwd=tmp_path, env=os.environ)

        assert exc_info.value.timeout == 0.3
        assert descendant_pid is not None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(descendant_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail(f"descendant process {descendant_pid} survived timeout")
    finally:
        if process is not None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            communicate(process)


def test_run_sequence_preserves_order_and_results(tmp_path: Path) -> None:
    parent_cwd = Path.cwd()
    parent_environment = dict(os.environ)
    runner = ApmLifecycleRunner(
        (
            sys.executable,
            "-c",
            (
                "import pathlib, sys; "
                "pathlib.Path('sequence.txt').open('a').write(sys.argv[1]); "
                "sys.exit(int(sys.argv[2]))"
            ),
        )
    )

    commands = (("A", "0"), ("B", "7"), ("C", "0"))
    results = runner.run_sequence(
        commands,
        expected_returncodes=(0, 7, 0),
        scenario_id="ordered-sequence",
        cwd=tmp_path,
        env=parent_environment,
    )

    assert [result.returncode for result in results] == [0, 7, 0]
    assert [result.command[-2:] for result in results] == list(commands)
    assert (tmp_path / "sequence.txt").read_text(encoding="utf-8") == "ABC"
    assert Path.cwd() == parent_cwd
    assert dict(os.environ) == parent_environment


def test_run_sequence_stops_at_first_unexpected_result_with_evidence(
    tmp_path: Path,
) -> None:
    command = (
        sys.executable,
        "-c",
        (
            "import pathlib, sys; "
            "pathlib.Path('stopped.txt').open('a').write(sys.argv[1]); "
            "print('stdout-' + sys.argv[1]); "
            "print('stderr-' + sys.argv[1], file=sys.stderr); "
            "sys.exit(int(sys.argv[2]))"
        ),
    )
    runner = ApmLifecycleRunner(command)

    with pytest.raises(AssertionError) as exc_info:
        runner.run_sequence(
            (("A", "0"), ("B", "7"), ("C", "0")),
            expected_returncodes=(0, 0, 0),
            scenario_id="stop-on-b",
            cwd=tmp_path,
            env=os.environ,
        )

    assert (tmp_path / "stopped.txt").read_text(encoding="utf-8") == "AB"
    assert str(exc_info.value) == (
        "scenario='stop-on-b'\n"
        f"cwd={str(tmp_path)!r}\n"
        "expected_returncode=0\n"
        "actual_returncode=7\n"
        f"command={(*command, 'B', '7')!r}\n"
        "stdout='stdout-B\\n'\n"
        "stderr='stderr-B\\n'"
    )


def test_run_sequence_rejects_misaligned_expectations(tmp_path: Path) -> None:
    runner = ApmLifecycleRunner(("unused",))

    with pytest.raises(ValueError, match="equal length"):
        runner.run_sequence(
            (("--help",),),
            expected_returncodes=(),
            scenario_id="invalid",
            cwd=tmp_path,
            env=os.environ,
        )


def test_command_result_is_immutable(tmp_path: Path) -> None:
    result = CommandResult(
        command=("command",),
        returncode=0,
        stdout="stdout",
        stderr="stderr",
        cwd=tmp_path,
    )

    with pytest.raises(FrozenInstanceError):
        result.returncode = 1


def _crashing_apm(tmp_path: Path) -> tuple[str, ...]:
    """An entry point named ``apm`` that prints a traceback and exits 0."""
    script = tmp_path / "apm"
    script.write_text(
        "import sys\nprint('Traceback (most recent call last):', file=sys.stderr)\n",
        encoding="utf-8",
    )
    return (sys.executable, str(script))


def test_the_output_oracle_fails_an_uncaught_symlink_loop_error(tmp_path: Path) -> None:
    """Negative control for links.loop_fails_closed (#6472): a command that stops on
    pathlib's loop error fails I8; a loop reported as a finding passes."""
    script = tmp_path / "apm"
    script.write_text(
        "import sys\nprint(\"Error: Symlink loop from '/p/apm_modules'\", file=sys.stderr)\n",
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner((sys.executable, str(script)))

    with pytest.raises(OutputOracleError, match="I8: stderr has an uncaught symlink loop error"):
        runner.run(("audit",), cwd=tmp_path, env=os.environ)

    script.write_text(
        'print("[!] drift check could not run: drift replay failed: '
        "Path '/p/apm_modules' is a symlink loop\")\n",
        encoding="utf-8",
    )
    reported = runner.run(("audit",), cwd=tmp_path, env=os.environ)
    assert reported.returncode == 0
    assert reported.stdout.splitlines() == [
        "[!] drift check could not run: drift replay failed: "
        "Path '/p/apm_modules' is a symlink loop"
    ]


def test_runner_passes_every_apm_result_through_the_output_oracle(tmp_path: Path) -> None:
    runner = ApmLifecycleRunner(_crashing_apm(tmp_path))

    with pytest.raises(OutputOracleError, match="I9: stderr has a Python traceback"):
        runner.run(("install",), cwd=tmp_path, env=os.environ)
    with pytest.raises(OutputOracleError, match="scenario='seq'"):
        runner.run_sequence(
            (("install",),),
            expected_returncodes=(0,),
            scenario_id="seq",
            cwd=tmp_path,
            env=os.environ,
        )


def test_disabling_the_runner_output_hook_lets_a_violation_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Mutation control: without the hook the same violating result is returned.
    monkeypatch.setattr(apm_lifecycle_runner, "_check_output", lambda *_a, **_k: None)
    runner = ApmLifecycleRunner(_crashing_apm(tmp_path))

    result = runner.run(("install",), cwd=tmp_path, env=os.environ)

    assert result.returncode == 0
    assert "Traceback (most recent call last)" in result.stderr


_NON_ASCII_MUTANT = (
    Path(__file__).parents[1] / "fixtures" / "output_mutants" / "non_ascii_status_line.py"
)


def test_output_oracle_kills_the_recorded_non_ascii_mutant(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    real = ApmLifecycleRunner((str(apm_binary_path),))
    assert real.run(("--version",), cwd=tmp_path, env=os.environ).returncode == 0

    mutant = ApmLifecycleRunner(apm_command(instrumented=True))
    env = preloaded_env(
        os.environ, _NON_ASCII_MUTANT.read_text(encoding="utf-8"), tmp_path / "mutant"
    )
    with pytest.raises(OutputOracleError, match=r"I6: stdout has characters outside printable"):
        mutant.run(("--version",), cwd=tmp_path, env=env)
