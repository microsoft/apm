"""S91: a bench run shows its instrument's resolution and each side's deterministic work.

A pre-registered bar is only usable once a negative-control journey (one the change
cannot affect) reads base == new within a window; otherwise the run is VOID. Each
side's file-system work is counted once, untimed, so "new does no more work" is
checked by counts, not by CPU noise.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import ci_bench, journeys

_PRINT_RESOLVE = "import os; print(os.environ.get('APM_RESOLVE_PARALLEL'))"

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _cell(root: Path, run_dir: str, shard: int, journey: str, cpu: float, fs=None) -> None:
    record = {
        "fixture": "tree-10",
        "journey": journey,
        "rtt_ms": 0.0,
        "cpu_p50_s": cpu,
        "error": "",
        "traffic": {},
        "samples": [{"cpu_s": cpu, "returncode": 0}],
        **({"fs": fs, "spawns": {"git": 1}} if fs is not None else {}),
    }
    path = root / f"shard-{shard}" / "runs" / run_dir / f"journeys-{journey}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(path.read_text(encoding="utf-8"))["results"] if path.exists() else []
    path.write_text(json.dumps({"results": [*existing, record]}), encoding="utf-8")


def _report(root: Path, capsys, *extra: str) -> tuple[int, str]:
    rc = ci_bench.main(["report", str(root), "--shards", "3", "--pairs", "1", *extra])
    return rc, capsys.readouterr().out


def _pairs(root: Path, journey: str, new_over_base: float, shards: int = 3) -> None:
    for shard in range(1, shards + 1):
        _cell(root, "base-00", shard, journey, 1.0)
        _cell(root, "new-00", shard, journey, new_over_base)


def test_a_control_inside_its_window_shows_the_instruments_resolution(tmp_path, capsys) -> None:
    # Six pairs: the fewest with an exact 95% band.
    _pairs(tmp_path, "copy-14-plugins", 1.01, shards=6)
    _pairs(tmp_path, "install-g-23-plugins-repass", 0.5, shards=6)

    rc, out = _report(tmp_path, capsys, "--control", "copy-14-plugins", "--shards", "6")

    assert rc == 0
    assert "| copy-14-plugins | 1.010 | [1.010, 1.010] | 6 | [0.980, 1.020] |" in out
    assert "**Verdict: instrument VALID**: resolution [1.010, 1.010] on 6 pairs" in out


@pytest.mark.parametrize(
    ("ratio", "control", "reason"),
    [
        (1.03, "copy-14-plugins", "control p50 1.03 outside [0.98, 1.02]"),
        (0.95, "copy-14-plugins", "control p50 0.95 outside [0.98, 1.02]"),
        (1.0, "install-noop", "control journey 'install-noop' has 0 cells, not 1"),
    ],
    ids=["noisy-up", "noisy-down", "missing"],
)
def test_a_control_outside_its_window_voids_the_run(tmp_path, capsys, ratio, control, reason):
    _pairs(tmp_path, "copy-14-plugins", ratio)

    rc, out = _report(tmp_path, capsys, "--control", control)

    assert rc == 1
    assert f"**Verdict: VOID (instrument)**: {reason}" in out


def test_a_run_without_a_control_says_it_cannot_carry_a_bar(tmp_path, capsys) -> None:
    _pairs(tmp_path, "copy-14-plugins", 1.0)

    rc, out = _report(tmp_path, capsys)

    assert rc == 0
    assert "**Verdict: UNCONTROLLED (instrument)**" in out


def test_the_band_takes_the_readme_order_statistic_ranks() -> None:
    # Exact binomial ranks: the old normal approximation gave (2, 7) at n=8 (93% coverage).
    assert ci_bench.band([9, 1, 8, 2, 7, 3, 6, 4, 5]) == (2, 8)
    assert ci_bench.band([1, 2, 3, 4, 5, 6, 7, 8]) == (1, 8)
    assert ci_bench.band([1, 2, 3, 4, 5, 6]) == (1, 6)
    assert ci_bench.band([1, 2, 3, 4, 5]) is None
    assert ci_bench.band([]) is None


_FS = {
    "stat_calls": 100,
    "lstat_calls": 40,
    "scandir_calls": 7,
    "open_reads": 30,
    "hash_objects": 12,
}


@pytest.mark.parametrize(
    ("new_fs", "verdict", "deltas", "same"),
    [
        (_FS, "yes", "equal", "exact"),
        ({**_FS, "stat_calls": 80}, "yes", "stat_calls -20", "exact"),
        ({**_FS, "scandir_calls": 9}, "NO", "scandir_calls +2", "exact"),
        ({**_FS, "hash_objects": 13}, "NO", "hash_objects +1", "exact"),
    ],
    ids=["equal", "less", "more", "more-hashing"],
)
def test_the_work_counts_compare_new_with_base(tmp_path, capsys, new_fs, verdict, deltas, same):
    for shard in (1, 2, 3):
        _cell(tmp_path, "counts-base", shard, "install-g-23-plugins-repass", 9.0, fs=_FS)
        _cell(tmp_path, "counts-new", shard, "install-g-23-plugins-repass", 9.0, fs=new_fs)

    _rc, out = _report(tmp_path, capsys)

    assert (
        f"| tree-10 | install-g-23-plugins-repass | {verdict} (3 runners) | {deltas} | {same} |"
        in out
    )
    assert "| 100/40/7/30 |" in out


@pytest.mark.parametrize(
    ("new_stats", "verdict", "deltas"),
    [((100, 101, 101), "yes", "stat_calls +1"), ((103, 103, 104), "NO", "stat_calls +3")],
    ids=["within-resolution", "beyond-resolution"],
)
def test_a_count_delta_within_the_runner_spread_is_no_work_change(
    tmp_path, capsys, new_stats, verdict, deltas
) -> None:
    for shard, base, new in zip((1, 2, 3), (100, 100, 101), new_stats, strict=True):
        _cell(tmp_path, "counts-base", shard, "j", 9.0, fs={**_FS, "stat_calls": base})
        _cell(tmp_path, "counts-new", shard, "j", 9.0, fs={**_FS, "stat_calls": new})

    _rc, out = _report(tmp_path, capsys)

    spread = max(max(new_stats) - min(new_stats), 1)
    assert f"| tree-10 | j | {verdict} (3 runners) | {deltas} | stat_calls {spread} |" in out


def test_abab_counts_each_sides_work_once_untimed(tmp_path, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(ci_bench.journeys, "main", lambda argv: calls.append(argv) or 0)
    args = argparse.Namespace(
        base_apm="b",
        new_apm="n",
        pairs=2,
        fixtures="tree-10",
        journeys="copy-14-plugins",
        rtt="0",
        out=str(tmp_path),
        profile=False,
        work_counts=True,
    )

    assert ci_bench.abab(args) == 0

    counted = [c for c in calls if "--count-fs" in c]
    assert [c[c.index("--apm") + 1] for c in counted] == ["b", "n"]
    assert [Path(c[c.index("--out") + 1]).name for c in counted] == ["counts-base", "counts-new"]
    assert all("--serial-resolve" in c for c in counted)
    # One work path for both sides: path-keyed store records then shard alike.
    assert len({c[c.index("--work") + 1] for c in counted}) == 1
    assert len(calls) - len(counted) == 4  # the timed pairs never load the fs counters


def test_a_serial_resolve_context_runs_the_resolver_sequentially(tmp_path) -> None:
    fixture = journeys.Fixture(name="tree-10", template=tmp_path, roots=(".",))
    world = SimpleNamespace(env=dict(os.environ))
    ctx = journeys.Context(fixture, world, [], tmp_path)
    ctx.serial_resolve = True
    probe = journeys.Exec([sys.executable, "-c", _PRINT_RESOLVE])

    code, out, _cpu, _wall_ns = ctx.timed_run(probe, tmp_path)

    assert code == 0
    assert out.split()[0] == "1"


def test_a_runner_that_counted_one_side_gives_no_verdict(tmp_path, capsys) -> None:
    for shard in (1, 2, 3):
        _cell(tmp_path, "counts-base", shard, "j", 9.0, fs=_FS)
    for shard in (1, 2):
        _cell(tmp_path, "counts-new", shard, "j", 9.0, fs=_FS)

    _rc, out = _report(tmp_path, capsys)

    assert "| tree-10 | j | n/a (a run failed or a runner lacks a side) |" in out


def test_a_control_present_in_two_fixtures_voids_the_run(tmp_path, capsys) -> None:
    _pairs(tmp_path, "copy-14-plugins", 1.0)
    for shard in (1, 2, 3):
        for run_dir in ("base-00", "new-00"):
            path = tmp_path / f"shard-{shard}" / "runs" / run_dir / "journeys-copy-14-plugins.json"
            report = json.loads(path.read_text(encoding="utf-8"))
            report["results"].append({**report["results"][0], "fixture": "tree-50"})
            path.write_text(json.dumps(report), encoding="utf-8")

    rc, out = _report(tmp_path, capsys, "--control", "copy-14-plugins")

    assert rc == 1
    assert "control journey 'copy-14-plugins' has 2 cells, not 1" in out


def test_hashed_bytes_is_never_compared_work(tmp_path, capsys) -> None:
    for shard in (1, 2, 3):
        _cell(tmp_path, "counts-base", shard, "j", 9.0, fs={**_FS, "hashed_bytes": 1000})
        _cell(tmp_path, "counts-new", shard, "j", 9.0, fs={**_FS, "hashed_bytes": 999})

    _rc, out = _report(tmp_path, capsys)

    assert "hashed_bytes" not in ci_bench._WORK_KEYS
    assert "| tree-10 | j | yes (3 runners) | equal | exact |" in out


def test_setup_and_counted_runs_share_one_env_under_serial_resolve(tmp_path) -> None:
    fixture = journeys.Fixture(name="tree-10", template=tmp_path, roots=(".",))
    world = SimpleNamespace(
        env={k: v for k, v in os.environ.items() if k != "APM_RESOLVE_PARALLEL"}
    )
    ctx = journeys.Context(fixture, world, [sys.executable, "-c", _PRINT_RESOLVE], tmp_path)
    ctx.serial_resolve = True

    setup = ctx.run([], tmp_path)  # what the replay setup's recording runs get
    _code, timed, _cpu, _wall_ns = ctx.timed_run([], tmp_path)  # what the counted run gets

    assert setup.returncode == 0
    assert setup.stdout.split()[0] == timed.split()[0] == "1"


def test_a_control_with_fewer_matched_pairs_than_runners_x_pairs_voids_the_run(
    tmp_path, capsys
) -> None:
    """Copilot ci_bench:744: 3 samples a side but 2 matched pairs is under-sampled."""
    _pairs(tmp_path, "copy-14-plugins", 1.0, shards=2)
    _cell(tmp_path, "base-00", 3, "copy-14-plugins", 1.0)
    _cell(tmp_path, "new-01", 3, "copy-14-plugins", 1.0)

    rc, out = _report(tmp_path, capsys, "--control", "copy-14-plugins")

    assert rc == 1
    assert "**Verdict: VOID (instrument)**" in out
    assert "fewer matched pairs" in out
