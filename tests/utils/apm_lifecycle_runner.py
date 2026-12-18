from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tests.utils.apm_launcher import guarded_env, is_engine_command


@dataclass(frozen=True)
class CommandResult:
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    cwd: Path


class _LifecycleTimeoutExpired(subprocess.TimeoutExpired):
    """Timeout with stable scenario evidence for pytest diagnostics."""

    def __init__(
        self,
        command: tuple[str, ...],
        timeout: float,
        *,
        scenario_id: str,
        cwd: Path,
        budget_seconds: float,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(command, timeout, output=stdout, stderr=stderr)
        self.scenario_id = scenario_id
        self.cwd = cwd
        self.budget_seconds = budget_seconds

    def __str__(self) -> str:
        return (
            f"scenario={self.scenario_id!r}\n"
            f"cwd={str(self.cwd)!r}\n"
            f"command={self.cmd!r}\n"
            f"budget_seconds={self.budget_seconds}\n"
            f"stdout={self.output!r}\n"
            f"stderr={self.stderr!r}"
        )


@contextlib.contextmanager
def _stdin_source(terminal_stdin: bool) -> Iterator[int]:
    """Yield the child's stdin: no console, or a fresh pty nobody writes to (POSIX).

    A prompt must never wait on (or read) the runner's console; on a pty it
    still never gets input, but ``isatty()`` is true as on a developer's terminal.
    """
    if not terminal_stdin:
        yield subprocess.DEVNULL
        return
    controller, child = os.openpty()
    try:
        yield child
    finally:
        os.close(child)
        os.close(controller)


class ApmLifecycleRunner:
    """Run an APM entry point with explicit process inputs and captured evidence.

    Integration tests pass the command selected by the canonical
    ``apm_binary_path`` fixture. Tests for runner mechanics may instead pass an
    unrelated explicit command such as the current Python interpreter.
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        timeout_seconds: float = 120.0,
        scenario_timeout_seconds: float = 300.0,
    ) -> None:
        self._command = tuple(command)
        self._timeout_seconds = timeout_seconds
        self._scenario_timeout_seconds = scenario_timeout_seconds

    def run(
        self,
        args: Sequence[str],
        *,
        scenario_id: str = "single-command",
        cwd: Path,
        env: Mapping[str, str],
        terminal_stdin: bool = False,
    ) -> CommandResult:
        """Run one command; ``terminal_stdin`` gives it a pseudo-terminal stdin (POSIX)."""
        result = self._run_with_timeout(
            args,
            cwd=cwd,
            env=env,
            timeout_seconds=self._timeout_seconds,
            scenario_id=scenario_id,
            budget_seconds=self._timeout_seconds,
            terminal_stdin=terminal_stdin,
        )
        _check_output(args, result, scenario_id=scenario_id, env=env)
        self._check_audit_parity(
            args,
            result,
            cwd=cwd,
            env=env,
            timeout_seconds=self._timeout_seconds,
            scenario_id=scenario_id,
            budget_seconds=self._timeout_seconds,
        )
        return result

    def _check_audit_parity(
        self,
        args: Sequence[str],
        result: CommandResult,
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout_seconds: float,
        scenario_id: str,
        budget_seconds: float,
    ) -> None:
        """Replay a read-only ``apm audit`` with records off; both must agree (#4940)."""
        if not _audit_parity_applies(args, env):
            return
        live = self._run_with_timeout(
            args,
            cwd=cwd,
            env={**env, _RECORDS_SWITCH: "0"},
            timeout_seconds=timeout_seconds,
            scenario_id=scenario_id,
            budget_seconds=budget_seconds,
        )
        _assert_audit_parity(result, live)

    def _run_with_timeout(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout_seconds: float,
        scenario_id: str,
        budget_seconds: float,
        terminal_stdin: bool = False,
    ) -> CommandResult:
        command = (*self._command, *args)
        with _stdin_source(terminal_stdin) as stdin:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=guarded_env(env) if is_engine_command(self._command) else dict(env),
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=os.name != "nt",
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
            )
            try:
                stdout, stderr = process.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                _terminate_process_tree(process)
                stdout, stderr = process.communicate()
                raise _LifecycleTimeoutExpired(
                    command,
                    timeout_seconds,
                    scenario_id=scenario_id,
                    cwd=cwd,
                    budget_seconds=budget_seconds,
                    stdout=stdout,
                    stderr=stderr,
                ) from exc
            except BaseException:
                # An interrupted run (Ctrl-C, an outer `timeout -s INT`) never leaves the
                # child's process group running on a shared host: kill it and reap it.
                _terminate_process_tree(process)
                process.wait(timeout=10)
                raise
        return CommandResult(
            command=command,
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
            cwd=cwd,
        )

    def run_sequence(
        self,
        commands: Sequence[Sequence[str]],
        *,
        expected_returncodes: Sequence[int],
        scenario_id: str,
        cwd: Path,
        env: Mapping[str, str],
    ) -> tuple[CommandResult, ...]:
        if len(commands) != len(expected_returncodes):
            raise ValueError("commands and expected_returncodes must have equal length")

        deadline = time.monotonic() + self._scenario_timeout_seconds
        results: list[CommandResult] = []
        for command, expected_returncode in zip(
            commands,
            expected_returncodes,
            strict=True,
        ):
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                raise _LifecycleTimeoutExpired(
                    (*self._command, *command),
                    0,
                    scenario_id=scenario_id,
                    cwd=cwd,
                    budget_seconds=self._scenario_timeout_seconds,
                )
            result = self._run_with_timeout(
                command,
                cwd=cwd,
                env=env,
                timeout_seconds=min(self._timeout_seconds, remaining_seconds),
                scenario_id=scenario_id,
                budget_seconds=self._scenario_timeout_seconds,
            )
            results.append(result)
            _check_output(command, result, scenario_id=scenario_id, env=env)
            self._check_audit_parity(
                command,
                result,
                cwd=cwd,
                env=env,
                timeout_seconds=max(deadline - time.monotonic(), 1.0),
                scenario_id=scenario_id,
                budget_seconds=self._scenario_timeout_seconds,
            )
            if result.returncode != expected_returncode:
                raise AssertionError(
                    _unexpected_result_evidence(
                        result,
                        scenario_id=scenario_id,
                        expected_returncode=expected_returncode,
                    )
                )
        return tuple(results)


# Drift replay served from render records must never change an audit (#4940):
# every read-only ``apm audit`` a lifecycle test runs is replayed fully live too.
_RECORDS_SWITCH = "APM_AUDIT_RECORDS"
_RECORDS_SUMMARY = re.compile(r"^\[i\] drift replay(?: peak memory)?: .*\n?", re.M)
# Flags that write: a second run would read what the first one wrote.
_MUTATING_AUDIT_FLAGS = frozenset({"--strip", "--output", "-o"})


def _writes(arg: str) -> bool:
    if arg in _MUTATING_AUDIT_FLAGS or arg.startswith("--output="):
        return True
    return arg.startswith("-o") and not arg.startswith("--")


def _audit_parity_applies(args: Sequence[str], env: Mapping[str, str]) -> bool:
    return (
        bool(args)
        and args[0] == "audit"
        and _RECORDS_SWITCH not in env
        and not any(_writes(arg) for arg in args[1:])
    )


# Per-run noise: fresh temp and replay scratch directory names.
_TEMP_NAME = re.compile(r"\b(?:tmp|apm_drift_)[A-Za-z0-9_]{8}\b")


def _without_temp_names(text: str) -> str:
    return _TEMP_NAME.sub("tmpXXXXXXXX", text)


def _diagnostics(stderr: str) -> list[str]:
    """The status-symbol lines of *stderr*, without the served/live summary."""
    return [
        _without_temp_names(line)
        for line in _RECORDS_SUMMARY.sub("", stderr).splitlines()
        if line.startswith("[")
    ]


def _assert_audit_parity(served: CommandResult, live: CommandResult) -> None:
    pairs = (
        ("exit", served.returncode, live.returncode),
        ("stdout", _without_temp_names(served.stdout), _without_temp_names(live.stdout)),
        ("diagnostics", _diagnostics(served.stderr), _diagnostics(live.stderr)),
    )
    for name, with_records, without in pairs:
        assert with_records == without, (
            f"audit {name} differs with render records on vs off (#4940)\n"
            f"command={served.command!r}\nrecords={with_records!r}\nlive={without!r}"
        )


def _check_output(
    args: Sequence[str],
    result: CommandResult,
    *,
    scenario_id: str,
    env: Mapping[str, str] | None = None,
) -> None:
    """Pass every result through the global output oracle (#4113)."""
    # Imported here: lifecycle_evidence imports this module.
    from tests.utils.lifecycle_evidence import check_cli_output

    check_cli_output(args, result, scenario_id=scenario_id, env=env)


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    """Terminate one isolated process group, including descendants."""
    if os.name == "nt":
        subprocess.run(
            ("taskkill", "/PID", str(process.pid), "/T", "/F"),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if process.poll() is None:
            process.kill()
        return

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        if process.poll() is None:
            process.kill()


def _unexpected_result_evidence(
    result: CommandResult,
    *,
    scenario_id: str,
    expected_returncode: int,
) -> str:
    return (
        f"scenario={scenario_id!r}\n"
        f"cwd={str(result.cwd)!r}\n"
        f"expected_returncode={expected_returncode}\n"
        f"actual_returncode={result.returncode}\n"
        f"command={result.command!r}\n"
        f"stdout={result.stdout!r}\n"
        f"stderr={result.stderr!r}"
    )
