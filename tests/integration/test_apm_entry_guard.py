"""The in-child entry guard fails a harness launch that bypasses the shipped entrypoint (#6295).

Negative control: ``python -m apm_cli.cli`` and ``from apm_cli.cli import main``
exit 86 with the guard on. Positive control: the launcher's ``apm`` command
runs, leaves an entered receipt, and the perf counters chained behind the
guard still write their log.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.utils.apm_launcher import (
    ENTRY_GUARD_EXIT,
    apm_command,
    assert_entered,
    guarded_env,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-test-harness-launch"),
]

_COUNTERS = Path(__file__).resolve().parents[1] / "benchmarks" / "spawn_counter"
# The bypass under test, launched on purpose (this module is the guard's own
# negative control and is on the launch rule's reviewed allowlist).
_BYPASS_MODULE = "apm_cli.cli"


def _run(argv: list[str], tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    base = {**os.environ, "HOME": str(tmp_path), "NO_COLOR": "1"}
    return subprocess.run(
        [*argv, "--help"],
        cwd=tmp_path,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    "argv",
    [
        [sys.executable, "-m", _BYPASS_MODULE],
        [sys.executable, "-c", "from apm_cli.cli import main; main()"],
    ],
    ids=["module", "cli-main"],
)
def test_a_launch_that_bypasses_the_entrypoint_exits_86(tmp_path: Path, argv: list[str]) -> None:
    log = tmp_path / "entries.jsonl"

    result = _run(argv, tmp_path, guarded_env({}, entry_log=log))

    assert result.returncode == ENTRY_GUARD_EXIT, result.stderr
    assert "APM_ENTRY_GUARD: the CLI ran without apm_cli.entrypoint.main" in result.stderr
    receipts = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert receipts and not any(receipt["entered"] for receipt in receipts)


def test_the_launcher_command_enters_the_entrypoint(tmp_path: Path) -> None:
    log = tmp_path / "entries.jsonl"

    result = _run(list(apm_command(instrumented=True)), tmp_path, guarded_env({}, entry_log=log))

    assert result.returncode == 0, result.stderr
    assert "APM_ENTRY_GUARD" not in result.stderr
    assert assert_entered(log) == 1


def test_the_counters_still_load_behind_the_guard(tmp_path: Path) -> None:
    entries, counts = tmp_path / "entries.jsonl", tmp_path / "counts.jsonl"
    env = guarded_env({"PYTHONPATH": str(_COUNTERS)}, entry_log=entries)
    env.update(APM_PERF_SPAWN_LOG=str(counts), APM_PERF_COUNT_FS="1")

    result = _run(list(apm_command(instrumented=True)), tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert assert_entered(entries) == 1
    assert counts.read_text(encoding="utf-8").strip(), "the chained counter wrote no log"
