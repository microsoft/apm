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

import hashlib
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
from tests.fixtures.perf.counters import run_counted
from tests.integration.test_perf_count_budgets import _assert_within_budget, _claude_plugin_tree

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.xdist_group("perf-count-budgets"),
    pytest.mark.promise("P-PERF-count-budgets", "P-LAW-replay.equals_full_run"),
    pytest.mark.skipif(sys.platform != "linux", reason="budgets are measured on Linux"),
]

_ROOT = Path(__file__).resolve().parents[2]
_FIXED_ROOT = os.path.realpath("/tmp")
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
    }
)


def _source_hash() -> str:
    digest = hashlib.sha256()
    for base in ("src", "pyproject.toml"):
        path = _ROOT / base
        files = [path] if path.is_file() else sorted(path.rglob("*"))
        for file in files:
            if file.is_file() and "__pycache__" not in file.parts:
                digest.update(file.relative_to(_ROOT).as_posix().encode() + b"\0")
                digest.update(file.read_bytes())
    return digest.hexdigest()[:16]


@pytest.fixture(scope="session")
def wheel_apm(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The ``apm`` console script of a wheel built from this tree, once per session."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("building the wheel needs uv")
    root = tmp_path_factory.getbasetemp() / f"apm-wheel-{_source_hash()}"
    venv = root / "venv"
    script = venv / "bin" / "apm"
    if script.is_file():
        return script
    dist = root / "dist"
    subprocess.run([uv, "build", "--wheel", "-q", "-o", str(dist)], cwd=_ROOT, check=True)
    (wheel,) = dist.glob("*.whl")
    subprocess.run([uv, "venv", "-q", str(venv), "--python", sys.executable], check=True)
    python = venv / "bin" / "python"
    subprocess.run([uv, "pip", "install", "-q", "--python", str(python), str(wheel)], check=True)
    return script


def _project_state(project: Path) -> dict[str, tuple[int, int]]:
    """Every project path's kind, size and mtime: a write, even one undone, moves one."""
    state = {".": (0, project.stat().st_mtime_ns)}
    for path in sorted(project.rglob("*")):
        info = path.lstat()
        state[path.relative_to(project).as_posix()] = (info.st_size, info.st_mtime_ns)
    return state


@pytest.fixture(scope="module")
def entrypoint_runs(wheel_apm: Path) -> Iterator[dict[str, tuple]]:
    """The world's own environment: per-run counter logs, its SSL_CERT_DIR set."""
    yield from _entrypoint_runs(wheel_apm, stable=False)


@pytest.fixture(scope="module")
def stable_runs(wheel_apm: Path) -> Iterator[dict[str, tuple]]:
    """An environment the record already serves: one counter log, no SSL_CERT_DIR."""
    yield from _entrypoint_runs(wheel_apm, stable=True)


def _entrypoint_runs(wheel_apm: Path, *, stable: bool) -> Iterator[dict[str, tuple]]:
    """Converge a loose-plugin project, then: a recording no-op, a hit, the full path."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        tree = _claude_plugin_tree(work / "plugin", ("opencode",))
        with serve_offline(tree, work / "world") as world:
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", "APM_INSTALL_FAST_PATH": "trace"}
            if stable:
                env.pop("SSL_CERT_DIR", None)
            setup, _ = run_counted(
                [str(wheel_apm), "install"], cwd=tree.project, env=env, log=work / "setup.jsonl"
            )
            assert setup.returncode == 0, setup.stdout[-3000:] + setup.stderr[-3000:]
            runs: dict[str, tuple] = {}
            for label, run_env in (
                ("record", env),
                ("hit", env),
                ("full", {**env, "APM_INSTALL_FAST_PATH": "0"}),
            ):
                before = _project_state(tree.project)
                world.reset_traffic()
                result, counts = run_counted(
                    [str(wheel_apm), "install"],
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
