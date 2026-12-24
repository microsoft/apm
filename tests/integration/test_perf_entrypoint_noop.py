"""The shipped console script's no-op costs no more than the full path (#6332).

PROMISE: P-PERF-count-budgets, P-LAW-replay.equals_full_run -- a repeat ``apm
install`` through the console script users run (``apm_cli.entrypoint``, which
wraps every run in the verified-state record) is served by a record hit that
costs no more syscalls than the full path and writes nothing in the project
(source: src/apm_cli/entrypoint.py, install/verdict_record.py).
CELL: OP=install(repeat) SRC=git PRIM=plugin(loose) SCOPE=project TGT=opencode
ENTRY=console-script(wheel) RUN=record|hit|full

The perf journeys run ``python -m apm_cli.cli``, which skips the entrypoint's
record replay and recording; these cells run the ``apm`` script of a wheel
built from this tree (an editable install keys its whole source tree, a cost no
shipped build pays). The world keeps its own environment: the counter's log
path and the offline world's ``SSL_CERT_DIR`` stay set, as a user's would.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.count_budgets import ENTRYPOINT_JOURNEYS, flatten
from tests.fixtures.perf.counters import run_counted as _run_counted
from tests.integration.test_perf_count_budgets import _assert_within_budget, _claude_plugin_tree

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.xdist_group("perf-count-budgets"),
    pytest.mark.promise("P-PERF-count-budgets", "P-LAW-replay.equals_full_run"),
    pytest.mark.skipif(sys.platform != "linux", reason="budgets are measured on Linux"),
]

_FIXED_ROOT = os.path.realpath("/tmp")
# Like every count journey: the child's PATH and PYTHONPATH are pinned under the row
# root, so the host's PATH (a verdict input the record MACs) never sizes a row.
run_counted = functools.partial(_run_counted, pin=True)
_HIT = "install fast path: no-op (verified-state record)"
# Every counter the full path records; a record hit must not exceed any of them (QL D1).
# Hashed bytes are bounded by the hit's own row instead: a hit MACs its inputs.
_COMPARED = frozenset(
    {
        "fs.files_written",
        "fs.hash_objects",
        "fs.lockfile_reads",
        "fs.lstat_calls",
        "fs.open_reads",
        "fs.realpath_calls",
        "fs.scandir_calls",
        "fs.stat_calls",
        "git.remote",
        "http.connects",
        "http.requests",
        "import.modules",
    }
)


def _project_state(project: Path) -> dict[str, tuple[int, int]]:
    """Every project path's kind, size and mtime: a write, even one undone, moves one."""
    state = {".": (0, project.stat().st_mtime_ns)}
    for path in sorted(project.rglob("*")):
        info = path.lstat()
        state[path.relative_to(project).as_posix()] = (info.st_size, info.st_mtime_ns)
    return state


@pytest.fixture(scope="module")
def entrypoint_runs(apm_wheel_binary: Path) -> Iterator[dict[str, tuple]]:
    """The world's own environment: per-run counter logs, its SSL_CERT_DIR set."""
    yield from _entrypoint_runs(apm_wheel_binary, stable=False)


@pytest.fixture(scope="module")
def stable_runs(apm_wheel_binary: Path) -> Iterator[dict[str, tuple]]:
    """An environment the record already serves: one counter log, no SSL_CERT_DIR."""
    yield from _entrypoint_runs(apm_wheel_binary, stable=True)


def _entrypoint_runs(apm_wheel_binary: Path, *, stable: bool) -> Iterator[dict[str, tuple]]:
    """Converge a loose-plugin project, then: a recording no-op, a hit, the full path."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        tree = _claude_plugin_tree(work / "plugin", ("opencode",))
        with serve_offline(tree, work / "world") as world:
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", "APM_INSTALL_FAST_PATH": "trace"}
            if stable:
                env.pop("SSL_CERT_DIR", None)
            setup, _ = run_counted(
                [str(apm_wheel_binary), "install"],
                cwd=tree.project,
                env=env,
                log=work / "setup.jsonl",
            )
            assert setup.returncode == 0, setup.stdout[-3000:] + setup.stderr[-3000:]
            runs: dict[str, tuple] = {}
            padded = {**env, "PATH": os.pathsep.join((f"/{'x' * 300}", env.get("PATH", "")))}
            for label, run_env in (
                ("record", env),
                ("hit", env),
                ("hit-padded-host-path", padded),
                ("full", {**env, "APM_INSTALL_FAST_PATH": "0"}),
            ):
                before = _project_state(tree.project)
                world.reset_traffic()
                result, counts = run_counted(
                    [str(apm_wheel_binary), "install"],
                    cwd=tree.project,
                    env=run_env,
                    log=work / ("run.jsonl" if stable else f"{label}.jsonl"),
                )
                after = _project_state(tree.project)
                changed = sorted(
                    k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
                )
                runs[label] = (result, flatten(counts, world.traffic().as_dict()), changed)
            yield runs
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_the_second_console_script_no_op_is_a_record_hit(entrypoint_runs) -> None:
    """The counter's log path and a stable SSL_CERT_DIR never force a miss (QL D3)."""
    result, _counts, _changed = entrypoint_runs["hit"]
    assert result.returncode == 0, result.stderr[-3000:]
    assert _HIT in result.stderr, result.stderr[-3000:]


def test_a_record_hit_costs_no_more_than_the_full_path(stable_runs) -> None:
    """QL D1: every syscall counter of a hit at or under the full path's."""
    result, hit, _changed = stable_runs["hit"]
    assert _HIT in result.stderr, result.stderr[-3000:]  # a hit is measured, not a miss
    _result, full, _changed = stable_runs["full"]
    recorded = set(full) - {"fs.hashed_bytes"}
    assert recorded == _COMPARED, f"compare every counter the full path records: {recorded}"
    assert set(hit) - {"fs.hashed_bytes"} <= recorded, set(hit) - recorded
    over = {name: (hit.get(name, 0), full[name]) for name in sorted(_COMPARED)}
    assert all(h <= f for h, f in over.values()), f"hit vs full path: {over}"


def test_a_record_hit_counts_the_same_on_any_host_path(stable_runs) -> None:
    """A longer host PATH changes no hit counter: the child runs in the pinned env."""
    result, hit, _changed = stable_runs["hit"]
    padded_result, padded, _changed = stable_runs["hit-padded-host-path"]
    assert _HIT in result.stderr and _HIT in padded_result.stderr, padded_result.stderr[-3000:]
    assert padded == hit


@pytest.mark.parametrize("run", ["record", "hit"])
def test_converged_install_writes_nothing_in_the_project(entrypoint_runs, run: str) -> None:
    """Through the console script, a no-op (recording or served) touches no project path."""
    result, _counts, changed = entrypoint_runs[run]
    assert result.returncode == 0, result.stderr[-3000:]
    assert changed == [], f"{run} wrote in the project: {changed}"


@pytest.mark.parametrize("journey", ENTRYPOINT_JOURNEYS)
def test_entrypoint_journey_stays_within_its_count_budget(entrypoint_runs, journey: str) -> None:
    """The record and the hit through the wheel's console script, each within its rows."""
    result, counts, _changed = entrypoint_runs[journey.rsplit("-", 1)[-1]]
    _assert_within_budget(journey, result, True, counts)


def _deployed_tree(project: Path, keep: frozenset[str]) -> dict[str, bytes]:
    """Every file an install wrote in the project, by bytes; the lock without its stamp."""
    tree = {}
    for path in sorted(project.rglob("*")):
        rel = path.relative_to(project).as_posix()
        # .apm-local/ holds this machine's random installation id, not deployed output.
        if rel in keep or rel.startswith(".apm-local/") or not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        if rel == "apm.lock.yaml":
            data = b"".join(
                line for line in data.splitlines(True) if not line.startswith(b"generated_at:")
            )
        tree[rel] = data
    return tree


def test_the_perf_counters_never_change_what_an_install_deploys(apm_wheel_binary: Path) -> None:
    """QL: APM_PERF_* leave the verdict inputs (#6578) only because they never change output.

    One world installs twice from the same starting files: once counted (every
    APM_PERF_* counter set) and once plain; the deployed trees are byte-identical.
    """
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        tree = _claude_plugin_tree(work / "plugin", ("opencode",))
        with serve_offline(tree, work / "world") as world:
            project = tree.project
            keep = frozenset(p.relative_to(project).as_posix() for p in project.rglob("*"))
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
            assert not any(name.startswith("APM_PERF_") for name in env), sorted(env)
            counted, _ = run_counted(
                [str(apm_wheel_binary), "install"],
                cwd=project,
                env=env,
                log=work / "c.jsonl",
                calls=True,
                pin=False,  # only APM_PERF_* (and the counter hook) differ from the plain run
            )
            assert counted.returncode == 0, counted.stdout[-3000:] + counted.stderr[-3000:]
            with_counters = _deployed_tree(project, keep)
            assert any(rel.startswith(".agents/skills/") for rel in with_counters), with_counters
            for path in sorted(project.iterdir()):
                if path.name not in keep:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
            plain = subprocess.run(
                [str(apm_wheel_binary), "install"],
                cwd=project,
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            assert plain.returncode == 0, plain.stdout[-3000:] + plain.stderr[-3000:]
            assert _deployed_tree(project, keep) == with_counters
    finally:
        shutil.rmtree(work, ignore_errors=True)
