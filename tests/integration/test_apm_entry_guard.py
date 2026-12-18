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
    preloaded_env,
    startup_env,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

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
        [sys.executable, "-c", "from apm_cli.commands.auth import auth; auth.main(['--help'])"],
    ],
    ids=["module", "cli-main", "command-module"],
)
def test_a_launch_that_bypasses_the_entrypoint_exits_86(tmp_path: Path, argv: list[str]) -> None:
    log = tmp_path / "entries.jsonl"

    result = _run(argv, tmp_path, guarded_env({}, entry_log=log))

    assert result.returncode == ENTRY_GUARD_EXIT, result.stderr
    assert "APM_ENTRY_GUARD: the CLI ran without apm_cli.entrypoint.main" in result.stderr
    receipts = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert receipts and not any(receipt["entered"] for receipt in receipts)


def test_an_unwritable_entry_log_never_lets_a_bypass_exit_0(tmp_path: Path) -> None:
    """Python ignores a failing atexit callback: a receipt that cannot be written must
    still stop a bypassed launch with the guard code (#6346)."""
    env = guarded_env({}, entry_log=tmp_path / "missing" / "entries.jsonl")

    result = _run([sys.executable, "-m", _BYPASS_MODULE], tmp_path, env)

    assert result.returncode == ENTRY_GUARD_EXIT, result.stderr
    assert "cannot write the entry receipt" in result.stderr


def test_the_launcher_command_enters_the_entrypoint(tmp_path: Path) -> None:
    log = tmp_path / "entries.jsonl"

    result = _run(list(apm_command(instrumented=True)), tmp_path, guarded_env({}, entry_log=log))

    assert result.returncode == 0, result.stderr
    assert "APM_ENTRY_GUARD" not in result.stderr
    assert assert_entered(log) == 1


@pytest.mark.parametrize("path", ["runner", "preload", "counted"])
def test_instrumented_children_keep_the_guard(tmp_path: Path, path: str) -> None:
    """A plain engine tuple, a fault and a counter all need an entry receipt."""
    from tests.fixtures.perf.counters import counted_env

    log = tmp_path / "entries.jsonl"
    marker = tmp_path / "loaded"
    env = {**os.environ, "HOME": str(tmp_path), "APM_TEST_ENTRY_LOG": str(log)}
    command = apm_command(instrumented=True)
    if path == "runner":
        result = ApmLifecycleRunner(tuple(command)).run(("--help",), cwd=tmp_path, env=env)
    else:
        if path == "preload":
            env = preloaded_env(env, f"open({str(marker)!r}, 'w').close()\n", tmp_path / "fault")
        else:
            env = counted_env(env, marker, fs=False)
        result = _run(list(command), tmp_path, env)
        assert marker.exists(), result.stderr
    assert result.returncode == 0, result.stderr
    assert assert_entered(log) == 1


def test_the_counters_still_load_behind_the_guard(tmp_path: Path) -> None:
    entries, counts = tmp_path / "entries.jsonl", tmp_path / "counts.jsonl"
    env = guarded_env({"PYTHONPATH": str(_COUNTERS)}, entry_log=entries)
    env.update(APM_PERF_SPAWN_LOG=str(counts), APM_PERF_COUNT_FS="1")

    result = _run(list(apm_command(instrumented=True)), tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert assert_entered(entries) == 1
    assert counts.read_text(encoding="utf-8").strip(), "the chained counter wrote no log"


def test_a_chained_preload_that_fails_stops_apm_before_it_runs(tmp_path: Path) -> None:
    """Python's site loader reports a failing sitecustomize and runs on; a chained preload
    (counters, a fault) that failed must not let apm succeed without it (#6346)."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "sitecustomize.py").write_text(
        "raise RuntimeError('preload broke')\n", encoding="utf-8"
    )
    entries = tmp_path / "entries.jsonl"
    env = guarded_env({"PYTHONPATH": str(broken)}, entry_log=entries)

    # The console script: a frozen APM_BINARY_PATH build never loads a sitecustomize.
    result = _run(list(apm_command(instrumented=True)), tmp_path, env)

    assert result.returncode == ENTRY_GUARD_EXIT, result.stderr
    assert "RuntimeError: preload broke" in result.stderr
    assert not entries.exists()


_SELF_SKIPPING_PRELOAD = """\
import importlib.machinery, importlib.util, os, sys
here = os.path.dirname(os.path.realpath(__file__))
with open(os.path.join(here, "ran"), "a", encoding="ascii") as ran:
    ran.write("x")
rest = [p for p in sys.path if os.path.realpath(p or os.curdir) != here]
spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
if spec is not None and spec.loader is not None:
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
"""


def test_a_preload_that_skips_only_itself_runs_once_and_the_chain_goes_on(
    tmp_path: Path,
) -> None:
    """A fault preload chaining by skipping only its own directory finds the guard again;
    each link still runs once, apm enters once, and the counters behind it load (#6346)."""
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_SELF_SKIPPING_PRELOAD, encoding="ascii")
    entries, counts = tmp_path / "entries.jsonl", tmp_path / "counts.jsonl"
    env = guarded_env(
        {"PYTHONPATH": os.pathsep.join([str(hook), str(_COUNTERS)])}, entry_log=entries
    )
    env.update(APM_PERF_SPAWN_LOG=str(counts), APM_PERF_COUNT_FS="1")

    result = _run(list(apm_command(instrumented=True)), tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert (hook / "ran").read_text(encoding="ascii") == "x"
    assert assert_entered(entries) == 1
    assert counts.read_text(encoding="utf-8").strip(), "the chained counter wrote no log"


def test_startup_probes_chain_once_behind_one_guard(tmp_path: Path) -> None:
    log = tmp_path / "entries.jsonl"
    order = tmp_path / "order"
    env = guarded_env({**os.environ, "HOME": str(tmp_path)}, entry_log=log)
    for label in ("isolation", "probe"):
        code = f"with open({str(order)!r}, 'a') as out: out.write('{label}\\n')\n"
        env = startup_env(env, code, tmp_path / label)

    result = _run(list(apm_command(instrumented=True)), tmp_path, env)
    assert result.returncode == 0, result.stderr
    assert order.read_text(encoding="utf-8").splitlines() == ["probe", "isolation"]
    assert assert_entered(log) == 1


@pytest.mark.parametrize("counted_last", [True, False], ids=["counted-last", "counted-first"])
def test_the_counters_and_a_probe_load_once_in_either_composition(
    tmp_path: Path, counted_last: bool
) -> None:
    """counted_env and startup_env compose either way without reloading each other."""
    from tests.fixtures.perf.counters import counted_env

    counts, order = tmp_path / "counts.jsonl", tmp_path / "order"
    code = f"with open({str(order)!r}, 'a') as out: out.write('probe\\n')\n"
    base = {**os.environ, "HOME": str(tmp_path)}
    if counted_last:
        env = counted_env(startup_env(base, code, tmp_path / "probe"), counts)
    else:
        env = startup_env(counted_env(base, counts), code, tmp_path / "probe")

    result = _run(list(apm_command(instrumented=True)), tmp_path, env)

    assert result.returncode == 0, result.stderr[-2000:]
    assert order.read_text(encoding="utf-8").splitlines() == ["probe"]
    assert counts.read_text(encoding="utf-8").strip(), "the chained counter wrote no log"
