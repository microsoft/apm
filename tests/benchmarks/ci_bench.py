#!/usr/bin/env python3
"""Interleaved base-vs-new journey benchmarks for CI runners, plus the report.

``abab`` runs the journeys harness once per side per pair, alternating the
order (A B, B A, A B, ...) so runner drift lands on both sides equally. Each
side keeps its own work directory, so neither CLI reads the other's cache.

``report`` merges every shard's JSON and prints a markdown table: CPU p50
(user+sys of apm and its children: wait4 on POSIX, a Job Object on Windows)
per side over all samples,
the median of the per-pair new/base CPU ratios, and the deterministic counts
(requests, round trips, connects, spawns). Wall p50 is reported only as
modeled-RTT wall (the mirror injects ``--rtt`` per round trip): evidence for
network-bound journeys such as a fresh install, never for CPU-bound ones,
since runners are shared VMs.

Each paired ratio prints as its p50 with the exact 95% order-statistic band
(``band``); fewer than 6 pairs have no band. Wall samples are ``perf_counter_ns`` around
each child's spawn and blocking reap; the report names the clock and its
measured step.

``abab --profile`` adds one cProfile run per cell on the new side (shard
artifacts carry ``profiles/*.txt``: cumulative and self-time top lists), the
relative-share attribution every perf lane starts from.

Examples::

    python -m tests.benchmarks.ci_bench abab --base-apm A/.venv/bin/apm \\
        --new-apm B/.venv/bin/apm --pairs 3 --fixtures tree-10 \\
        --journeys install-noop,install-locked-warm --rtt 30 --out build/abab
    python -m tests.benchmarks.ci_bench report build/abab --json result.json
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import statistics
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.benchmarks import journeys, release_engagement  # noqa: E402

SIDES = ("base", "new")


def abab(args: argparse.Namespace, run=None) -> int:
    run = run or journeys.main
    out = Path(args.out).resolve()
    apms = {"base": args.base_apm, "new": args.new_apm}
    # Release cells (#6279): the fresh journeys carry the verdict-record trace too.
    trace = ["--trace-fresh"] if getattr(args, "trace_fresh", False) else []
    failed = 0
    if args.profile:
        failed |= run(
            [
                "run",
                "--apm",
                apms["new"],
                "--fixtures",
                args.fixtures,
                "--journeys",
                args.journeys,
                "--rtt",
                args.rtt,
                "--rtt-journeys",
                args.journeys,
                "--runs",
                "1",
                "--profile",
                "--max-load",
                "1000000",
                "--load-wait-min",
                "0",
                "--work",
                str(out / "work" / "profile"),
                "--out",
                str(out / "profile"),
            ]
        )
    # A frozen binary never loads the counter hook: its spawn counts are N/A, not 0.
    counts = [] if getattr(args, "population", "sha") == "binary" else ["--counts"]
    for pair in range(args.pairs):
        order = SIDES if pair % 2 == 0 else tuple(reversed(SIDES))
        for side in order:
            print(f"[>] pair {pair + 1}/{args.pairs} side {side}", flush=True)
            failed |= run(
                [
                    "run",
                    "--apm",
                    apms[side],
                    "--fixtures",
                    args.fixtures,
                    "--journeys",
                    args.journeys,
                    "--rtt",
                    args.rtt,
                    "--rtt-journeys",
                    args.journeys,
                    "--runs",
                    "1",
                    *counts,
                    "--max-load",
                    "1000000",
                    "--load-wait-min",
                    "0",
                    "--work",
                    str(out / "work" / side),
                    "--out",
                    str(out / "runs" / f"{side}-{pair:02d}"),
                    *trace,
                ]
            )
    # A frozen binary never loads the counter hook: its counts are N/A, not zero.
    if getattr(args, "work_counts", False) and getattr(args, "population", "sha") != "binary":
        failed |= _count_work(args, apms, out, run, trace)
    return 1 if failed else 0


# The untimed work-count run's directory prefix (``runs/counts-<side>``): never a pair.
COUNTS_RUN = "counts-"


def _count_work(
    args: argparse.Namespace, apms: dict, out: Path, run=None, trace: list[str] | None = None
) -> int:
    """One untimed run per side with every file-system counter on (S91).

    The resolve runs sequentially: the parallel resolve's workers race on a few
    memos, which moves counts by a few calls between runs of one build (#5838).

    The counters wrap stat, lstat, scandir and realpath and audit every open, so
    this run's timings are never compared; its counts are deterministic work.
    """
    failed = 0
    # One absolute path for both sides and every runner: local-package keys hash the
    # source path, so a different work dir walks a different set of store shards.
    work = Path(tempfile.gettempdir()) / "apm-bench-work-counts"
    for side in SIDES:
        print(f"[>] work counts side {side}", flush=True)
        shutil.rmtree(work, ignore_errors=True)
        failed |= (run or journeys.main)(
            [
                "run",
                "--apm",
                apms[side],
                "--fixtures",
                args.fixtures,
                "--journeys",
                args.journeys,
                "--rtt",
                args.rtt,
                "--rtt-journeys",
                args.journeys,
                "--runs",
                "1",
                "--counts",
                "--count-fs",
                "--serial-resolve",
                "--max-load",
                "1000000",
                "--load-wait-min",
                "0",
                "--work",
                str(work),
                "--out",
                str(out / "runs" / f"{COUNTS_RUN}{side}"),
                *(trace or []),
            ]
        )
    shutil.rmtree(work, ignore_errors=True)
    return failed


_shard_of = release_engagement.shard_of


def _load(root: Path) -> dict:
    """{(fixture, journey, rtt): {side: [(shard_pair, record), ...]}} from every JSON."""
    cells: dict = {}
    for path in sorted(root.rglob("journeys-*.json")):
        run_dir = path.parent.name
        side, _, pair = run_dir.partition("-")
        if side not in SIDES:
            continue
        shard = _shard_of(path, root)
        report = json.loads(path.read_text(encoding="utf-8"))
        for record in report["results"]:
            key = (record["fixture"], record["journey"], record["rtt_ms"])
            cells.setdefault(key, {}).setdefault(side, []).append((f"{shard}/{pair}", record))
    return cells


def timers(root: Path) -> list[str]:
    """Each distinct wall clock (and its measured step) the runs under *root* recorded."""
    seen: list[str] = []
    for path in sorted(root.rglob("journeys-*.json")):
        meta = json.loads(path.read_text(encoding="utf-8")).get("meta") or {}
        text = journeys._timer_text(meta.get("timer"))
        if text not in seen:
            seen.append(text)
    return seen


def _total(counts: dict | None) -> int | None:
    return None if counts is None else sum(counts.values())


def _cpu(record: dict) -> float | None:
    return None if record.get("error") else record.get("cpu_p50_s")


def _wall(record: dict) -> float | None:
    return None if record.get("error") else record.get("p50_s")


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 4) if values else None


def _ratios(sides: dict, metric) -> list[float]:
    """The per-pair new/base ratios of *metric*, pairs keyed by (runner shard, pair)."""
    # A label seen twice on one side is ambiguous: no pair at all (the cell is VOID).
    if release_engagement.duplicate_labels(sides):
        return []
    base_by_pair = {p: metric(r) for p, r in sides.get("base", [])}
    new_by_pair = {p: metric(r) for p, r in sides.get("new", [])}
    return [
        new / base_by_pair[p]
        for p, new in new_by_pair.items()
        if new is not None and base_by_pair.get(p)
    ]


def _paired(sides: dict, metric) -> float | None:
    """Median of the per-pair new/base ratios of *metric*."""
    return _median(_ratios(sides, metric))


def band(ratios: list[float]) -> tuple[float, float] | None:
    """The exact 95% order-statistic band of the median (scripts/perf/README.md, step 5).

    Ranks k and n-k+1 (1-based) for the largest k with 2 * P(Binomial(n, 1/2) < k)
    <= 0.05, so the band covers the median with >= 95% probability. Fewer than 6
    ratios have no such band: None.
    """
    ordered = sorted(ratios)
    n = len(ordered)
    k = tail = 0
    # 2 * tail / 2**n <= 0.05, in integers.
    while 40 * (tail + math.comb(n, k)) <= 2**n:
        tail += math.comb(n, k)
        k += 1
    if k == 0:
        return None
    return round(ordered[k - 1], 4), round(ordered[n - k], 4)


def summarize(root: Path) -> list[dict]:
    rows = []
    for (fixture, journey, rtt), sides in sorted(_load(root).items()):
        row: dict = {"fixture": fixture, "journey": journey, "rtt_ms": rtt}
        for side in SIDES:
            records = [r for _, r in sides.get(side, [])]
            cpus = [c for c in map(_cpu, records) if c is not None]
            last = records[-1] if records else {}
            traffic = last.get("traffic") or {}
            row[side] = {
                "samples": len(cpus),
                "errors": sum(1 for r in records if r.get("error")),
                "cpu_p50_s": round(statistics.median(cpus), 4) if cpus else None,
                "cpu_min_s": round(min(cpus), 4) if cpus else None,
                "cpu_max_s": round(max(cpus), 4) if cpus else None,
                "wall_p50_s": _median([w for w in map(_wall, records) if w is not None]),
                "requests": traffic.get("requests"),
                "round_trips": traffic.get("round_trips"),
                "connects": traffic.get("connects"),
                "spawns": _total(last.get("spawns")),
                "spawns_by_exe": last.get("spawns"),
                "modules": last.get("modules"),
            }
        row["paired_new_over_base"] = _paired(sides, _cpu)
        row["paired_band"] = band(_ratios(sides, _cpu))
        row["paired_n"] = len(_ratios(sides, _cpu))
        row["paired_wall_new_over_base"] = _paired(sides, _wall)
        row["paired_wall_band"] = band(_ratios(sides, _wall))
        row["paired_wall_n"] = len(_ratios(sides, _wall))
        if any("oracle" in r for side in sides.values() for _, r in side):
            row["oracle"] = _oracle(sides)
        engagement = _engagement(sides)
        if any(engagement.values()):
            row["engagement"] = engagement
        rows.append(row)
    return rows


# A replay journey's untimed recording run, tallied beside the timed outcomes.
RECORDING_RUN = "recording run: "


def _engagement(sides: dict) -> dict:
    """Fast-path outcome counts per side, from each sample's verdict-record trace.

    For a traced journey a sample with no outcome counts as ``untraced``: the record
    did not engage. That count is always reported, never dropped as empty.
    """
    counts: dict = {}
    for side in SIDES:
        tally: dict[str, int] = {}
        for _, record in sides.get(side, []):
            for sample in record.get("samples", []):
                outcome = sample.get("replay") or ("untraced" if record.get("traced") else "")
                if outcome:
                    tally[outcome] = tally.get(outcome, 0) + 1
                if recording := sample.get("recording"):
                    key = f"{RECORDING_RUN}{recording}"
                    tally[key] = tally.get(key, 0) + 1
        counts[side] = dict(sorted(tally.items()))
    return counts


def _oracle(sides: dict) -> dict:
    """Distinct deployed-output oracles per side; equal when one value spans both sides."""
    seen: dict = {}
    for side in SIDES:
        values = {
            json.dumps(oracle, sort_keys=True)
            for _, record in sides.get(side, [])
            for sample in record.get("samples", [])
            if (oracle := sample.get("oracle"))
        }
        seen[side] = [json.loads(v) for v in sorted(values)]
    equal = len(seen["base"]) == 1 and seen["base"] == seen["new"]
    return {**seen, "equal": equal}


def _change(before, after) -> str:
    """``base->new``, or ``-`` when neither side has the value."""
    if before is None and after is None:
        return "-"
    return f"{journeys._cell(before)}->{journeys._cell(after)}"


def _paired_cell(p50: float | None, band_: tuple[float, float] | None, n: int) -> str:
    """A paired ratio's p50 with its 95% band; fewer than 6 pairs carry none."""
    if p50 is None:
        return "-"
    if band_ is None:
        return f"{p50:.3f} (n={n}, no CI)"
    return f"{p50:.3f} [{band_[0]:.3f}, {band_[1]:.3f}]"


def _counted(before, after) -> str:
    """``base->new`` hook counts; N/A when neither side ran the counter hook."""
    return "N/A" if before is None and after is None else f"{before}->{after}"


def render(rows: list[dict], meta: dict) -> str:
    lines = [
        "## Perf bench: base vs new (CPU user+sys incl. children; counts)",
        "",
        f"base `{meta.get('base', '?')}` -> new `{meta.get('new', '?')}`; "
        f"{meta.get('shards', '?')} runners x {meta.get('pairs', '?')} interleaved pairs. "
        "Wall is modeled-RTT wall: evidence for network-bound journeys only. "
        "Paired ratios: p50 [95% order-statistic band].",
        *(f"Wall clock: {timer}" for timer in meta.get("timers") or ()),
        *_render_instrument(meta.get("instrument")),
        "",
        "| fixture | journey | rtt ms | base CPU p50 s | new CPU p50 s | speedup x | "
        "CPU removed | paired new/base [95% CI] | wall p50 s base->new | "
        "paired wall [95% CI] | "
        "requests base->new | round trips base->new | connects base->new | "
        "spawns base->new | samples base/new | errors base/new |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        b, n = row["base"], row["new"]
        speedup = removed = "-"
        if b["cpu_p50_s"] and n["cpu_p50_s"]:
            speedup = f"{b['cpu_p50_s'] / n['cpu_p50_s']:.2f}x"
            removed = f"{(1 - n['cpu_p50_s'] / b['cpu_p50_s']) * 100:+.1f}%"
        paired = _paired_cell(
            row["paired_new_over_base"], row.get("paired_band"), row.get("paired_n", 0)
        )
        wall = _paired_cell(
            row.get("paired_wall_new_over_base"),
            row.get("paired_wall_band"),
            row.get("paired_wall_n", 0),
        )
        lines.append(
            f"| {row['fixture']} | {row['journey']} | {row['rtt_ms']:g} "
            f"| {journeys._cell(b['cpu_p50_s'])} | {journeys._cell(n['cpu_p50_s'])} "
            f"| {speedup} | {removed} | {paired} "
            f"| {_change(b.get('wall_p50_s'), n.get('wall_p50_s'))} | {wall} "
            f"| {b['requests']}->{n['requests']} "
            f"| {_change(b.get('round_trips'), n.get('round_trips'))} "
            f"| {_change(b.get('connects'), n.get('connects'))} "
            f"| {_counted(b['spawns'], n['spawns'])} "
            f"| {b['samples']}/{n['samples']} | {b['errors']}/{n['errors']} |"
        )
    lines += _render_oracles(rows) + _render_comparators(rows) + _render_engagement(rows)
    lines += _render_work_counts(meta.get("work_counts") or [])
    return "\n".join(lines) + "\n"


# -- S91: the instrument's resolution and deterministic work --------------------

DEFAULT_WINDOW = (0.98, 1.02)


def instrument(rows: list[dict], control: str | None, window: tuple[float, float]) -> dict:
    """The negative control's paired p50 and band; VOID when its p50 leaves *window*.

    A pre-registered bar is usable only after the instrument shows, on a journey
    the change cannot affect, that it reads base == new within the window (S91).
    """
    if not control:
        return {"control": None, "verdict": "UNCONTROLLED"}
    cells = [r for r in rows if r["journey"] == control]
    p50 = cells[0]["paired_new_over_base"] if len(cells) == 1 else None
    result = {
        "control": control,
        "window": list(window),
        "p50": p50,
        "band": cells[0]["paired_band"] if len(cells) == 1 else None,
        "n": cells[0]["paired_n"] if len(cells) == 1 else 0,
    }
    if len(cells) != 1:
        result["verdict"] = "VOID"
        result["reason"] = f"control journey {control!r} has {len(cells)} cells, not 1"
    elif p50 is None or not window[0] <= p50 <= window[1]:
        result["verdict"] = "VOID"
        result["reason"] = f"control p50 {p50} outside [{window[0]}, {window[1]}]"
    else:
        result["verdict"] = "VALID"
    return result


def _render_instrument(result: dict | None) -> list[str]:
    if not result:
        return []
    lines = ["", "### Instrument resolution (negative control, S91)", ""]
    if result["control"] is None:
        return [
            *lines,
            "No negative control named (`CONTROL`): this run cannot carry a pre-registered "
            "bar (S91).",
            "",
            "**Verdict: UNCONTROLLED (instrument)**",
        ]
    band_ = result["band"]
    band_text = "none (< 6 pairs)" if band_ is None else f"[{band_[0]:.3f}, {band_[1]:.3f}]"
    p50 = result["p50"]
    lo, hi = result["window"]
    lines += [
        "| control | paired new/base p50 | 95% band (resolution) | pairs | window |",
        "|---|---|---|---|---|",
        f"| {result['control']} | {'-' if p50 is None else f'{p50:.3f}'} | {band_text} "
        f"| {result['n']} | [{lo:.3f}, {hi:.3f}] |",
        "",
    ]
    if result["verdict"] == "VOID":
        lines.append(f"**Verdict: VOID (instrument)**: {result['reason']}")
    else:
        lines.append(
            f"**Verdict: instrument VALID**: resolution {band_text} on {result['n']} pairs"
        )
    return lines


# Compared work. hashed_bytes is never one: hashed strings embed the base/new
# checkout path, so it measures path length, not work.
_WORK_KEYS = (
    "stat_calls",
    "lstat_calls",
    "scandir_calls",
    "realpath_calls",
    "open_reads",
    "files_written",
    "lockfile_reads",
    "hash_objects",
)


def _work(record: dict) -> dict | None:
    """One counted run's work: file-system counters plus spawns (None on error)."""
    if record.get("error"):
        return None
    fs = record.get("fs") or {}
    work = {key: int(fs.get(key, 0)) for key in _WORK_KEYS}
    work["spawns"] = _total(record.get("spawns")) or 0
    return work


def work_counts(root: Path) -> list[dict]:
    """Per cell: each side's counted work per runner, and whether new <= base on every key."""
    cells: dict = {}
    for path in sorted(root.rglob("journeys-*.json")):
        run_dir = path.parent.name
        if not run_dir.startswith(COUNTS_RUN):
            continue
        side = run_dir[len(COUNTS_RUN) :]
        if side not in SIDES:
            continue
        shard = _shard_of(path, root)
        for record in json.loads(path.read_text(encoding="utf-8"))["results"]:
            key = (record["fixture"], record["journey"], record["rtt_ms"])
            cells.setdefault(key, {}).setdefault(side, {})[shard] = _work(record)
    rows = []
    for (fixture, journey, rtt), sides in sorted(cells.items()):
        shards = sorted(set(sides.get("base", {})) & set(sides.get("new", {})))
        every = set(sides.get("base", {})) | set(sides.get("new", {}))
        pairs = [(sides["base"][s], sides["new"][s]) for s in shards]
        complete = (
            bool(pairs)
            and set(shards) == every  # a runner that counted one side only: no verdict
            and all(b is not None and n is not None for b, n in pairs)
        )
        row = {"fixture": fixture, "journey": journey, "rtt_ms": rtt, "runners": len(shards)}
        if not complete:
            row.update(new_le_base=None, deltas={}, deterministic=False)
            rows.append(row)
            continue
        keys = sorted({k for b, n in pairs for k in (*b, *n)})
        base = {k: statistics.median(b.get(k, 0) for b, _ in pairs) for k in keys}
        new = {k: statistics.median(n.get(k, 0) for _, n in pairs) for k in keys}
        # The counts' own resolution: how far one side's count moves between runners
        # (thread interleaving). A delta within it is not a work change.
        spread = {
            k: max(
                max(v) - min(v)
                for v in ([b.get(k, 0) for b, _ in pairs], [n.get(k, 0) for _, n in pairs])
            )
            for k in keys
        }
        deltas = {k: new[k] - base[k] for k in keys}
        row["new_le_base"] = all(deltas[k] <= spread[k] for k in keys)
        row["deltas"] = {k: int(d) for k, d in deltas.items() if d}
        row["resolution"] = {k: v for k, v in spread.items() if v}
        row["deterministic"] = not row["resolution"]
        row["base"] = {k: int(v) for k, v in base.items()}
        rows.append(row)
    return rows


def _render_work_counts(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    lines = [
        "",
        "### Deterministic work counts (untimed run per side, every runner)",
        "",
        "| fixture | journey | counts new <= base | deltas new-base (medians over runners) "
        "| resolution (max spread between runners) | base stat/lstat/scandir/open |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        verdict = {
            True: f"yes ({row['runners']} runners)",
            False: f"NO ({row['runners']} runners)",
            None: "n/a (a run failed or a runner lacks a side)",
        }[row["new_le_base"]]
        deltas = "; ".join(f"{k} {v:+d}" for k, v in row["deltas"].items()) or "equal"
        base = row.get("base") or {}
        work = "/".join(
            str(base.get(k, "-"))
            for k in ("stat_calls", "lstat_calls", "scandir_calls", "open_reads")
        )
        resolution = "; ".join(f"{k} {v}" for k, v in row.get("resolution", {}).items())
        lines.append(
            f"| {row['fixture']} | {row['journey']} | {verdict} | {deltas} "
            f"| {resolution or 'exact'} | {work} |"
        )
    return lines


def _oracle_cell(oracles: list[dict], key: str) -> str:
    return ", ".join(str(o.get(key, "-")) for o in oracles) or "-"


def _render_oracles(rows: list[dict]) -> list[str]:
    """Deployed-output digests per side; a mismatch fails the run (``_incomplete``)."""
    checked = [r for r in rows if "oracle" in r]
    if not checked:
        return []
    lines = [
        "",
        "### Deployed-output oracle (base vs new, every sample)",
        "",
        "| fixture | journey | deployed base | deployed new | lockfile base | lockfile new "
        "| skills base->new | files base->new | equal |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in checked:
        o = row["oracle"]
        cells = [
            f"{_oracle_cell(o[side], key)}" for key in ("deployed", "lockfile") for side in SIDES
        ]
        lines.append(
            f"| {row['fixture']} | {row['journey']} | "
            + " | ".join(cells)
            + f" | {_oracle_cell(o['base'], 'skills')}->{_oracle_cell(o['new'], 'skills')}"
            f" | {_oracle_cell(o['base'], 'files')}->{_oracle_cell(o['new'], 'files')}"
            f" | {'yes' if o['equal'] else 'NO'} |"
        )
    return lines


def _render_engagement(rows: list[dict]) -> list[str]:
    engaged = [r for r in rows if "engagement" in r]
    if not engaged:
        return []
    lines = ["", "### Fast-path engagement (samples per outcome)", ""]
    lines += ["| fixture | journey | base | new |", "|---|---|---|---|"]
    for row in engaged:
        cells = [_engagement_cell(row["engagement"][side]) for side in SIDES]
        lines.append(f"| {row['fixture']} | {row['journey']} | {cells[0]} | {cells[1]} |")
    return lines


def _engagement_cell(tally: dict) -> str:
    """``outcome: n`` per outcome; ``untraced`` as ``untraced: n/m samples``."""
    total = sum(n for outcome, n in tally.items() if not outcome.startswith(RECORDING_RUN))
    cells = [
        f"untraced: {count}/{total} samples" if outcome == "untraced" else f"{outcome}: {count}"
        for outcome, count in tally.items()
    ]
    return "; ".join(cells) or "-"


# Same-runner comparators: (apm journey, comparator journey) timed in one job.
COMPARATORS = (("install-g-14-plugins", "copy-14-plugins"),)


def _render_comparators(rows: list[dict]) -> list[str]:
    """CPU p50 of an apm journey over its raw comparator's, per side (same runners)."""
    by_key = {(r["fixture"], r["journey"], r["rtt_ms"]): r for r in rows}
    lines = []
    for (fixture, journey, rtt), row in by_key.items():
        for apm_journey, comparator in COMPARATORS:
            other = by_key.get((fixture, comparator, rtt))
            if journey != apm_journey or other is None:
                continue
            ratios = []
            for side in SIDES:
                apm_cpu, raw_cpu = row[side]["cpu_p50_s"], other[side]["cpu_p50_s"]
                ratios.append(f"{apm_cpu / raw_cpu:.1f}x" if apm_cpu and raw_cpu else "-")
            lines.append(f"| {journey} / {comparator} | {ratios[0]} | {ratios[1]} |")
    if not lines:
        return []
    header = [
        "",
        "### apm vs raw comparator (CPU p50 ratio, same runners)",
        "",
        "| journeys | base | new |",
        "|---|---|---|",
    ]
    return header + lines


def report(args: argparse.Namespace) -> int:
    rows = summarize(Path(args.root))
    meta = {"base": args.base, "new": args.new, "shards": args.shards, "pairs": args.pairs}
    window_text = getattr(args, "control_window", None) or ",".join(map(str, DEFAULT_WINDOW))
    window = tuple(float(x) for x in window_text.split(","))
    meta["instrument"] = instrument(rows, getattr(args, "control", None), window)
    _void_an_incomplete_control(meta["instrument"], rows, args)
    meta["work_counts"] = work_counts(Path(args.root))
    meta["timers"] = timers(Path(args.root))
    release_void, settled = False, set()
    budget_code = 0
    text = render(rows, meta)
    if getattr(args, "budget", None) and not getattr(args, "release", False):
        print("[x] --budget judges release cells: add --release", file=sys.stderr)
        return 2
    if getattr(args, "release", False):
        population = getattr(args, "population", "sha")
        expected = (
            int(args.shards) * int(args.pairs)
            if str(args.shards).isdigit() and str(args.pairs).isdigit()
            else None
        )
        cells = release_engagement.evaluate(
            _load(Path(args.root)), Path(args.root), population, expected
        )
        _void_incomplete_cells(cells, rows, args)
        meta["release"] = {"population": population, "cells": cells}
        text += "\n".join(release_engagement.render(cells, population)) + "\n"
        if getattr(args, "budget", None):
            try:
                meta["budget"] = _judge_budget(args, rows, cells, meta, population)
            except (release_engagement.BudgetError, OSError, ValueError, KeyError) as exc:
                print(f"[x] budget: {exc}", file=sys.stderr)
                return 2
            text += "\n".join(release_engagement.render_budget(meta["budget"])) + "\n"
            budget_code = release_engagement.budget_exit(meta["budget"])
        # A rerun never re-checks a cell settled in attempt 1: its verdict is carried.
        settled = release_engagement.carried(meta.get("budget"))
        release_void = not cells or any(
            c["verdict"] == "VOID" and _cell(c) not in settled for c in cells
        )
    print(text, end="")
    if args.json:
        Path(args.json).write_text(
            json.dumps({"meta": meta, "rows": rows}, indent=2) + "\n", encoding="utf-8"
        )
    void = meta["instrument"]["verdict"] == "VOID" or release_void
    live = [r for r in rows if _cell(r) not in settled]
    return 1 if void or not rows or any(_incomplete(r, args) for r in live) else budget_code


def _judge_budget(
    args: argparse.Namespace, rows: list[dict], cells: list[dict], meta: dict, population: str
) -> dict:
    """The #6279 budget verdicts; ``--prior`` makes this report attempt 1's one rerun."""
    budget = release_engagement.load_budget(Path(args.budget))
    prior = None
    if getattr(args, "prior", None):
        prior = json.loads(Path(args.prior).read_text(encoding="utf-8"))["meta"].get("budget")
        if prior is None:
            raise release_engagement.BudgetError(f"{args.prior} carries no budget verdicts")
    comparison = {"base": meta["base"], "new": meta["new"], "population": population}
    release_engagement.check_rerun(prior, budget, comparison)
    return release_engagement.judge(
        rows, cells, budget, meta["instrument"]["verdict"], population, prior, comparison
    )


def _void_an_incomplete_control(result: dict, rows: list[dict], args: argparse.Namespace) -> None:
    """A control with a failed sample, unequal outputs or missing pairs proves nothing.

    Checked before rendering and judging, so no cell of such a run is PASS or
    rerunnable and no later rerun can carry one.
    """
    control = result.get("control")
    if result.get("verdict") != "VALID" or not control:
        return
    control_rows = [r for r in rows if r["journey"] == control]
    if any(_incomplete(r, args) for r in control_rows):
        result["verdict"] = "VOID"
        result["reason"] = (
            f"control journey {control!r} is incomplete (a failed sample, unequal outputs "
            "or fewer samples than runners x pairs)"
        )
    elif str(args.shards).isdigit() and str(args.pairs).isdigit():
        expected = int(args.shards) * int(args.pairs)
        paired = min((r.get("paired_n", 0) for r in control_rows), default=0)
        if paired < expected:  # samples a side can match while pairs do not (ci_bench:744)
            result["verdict"] = "VOID"
            result["reason"] = (
                f"control journey {control!r} has {paired} matched pairs, "
                f"fewer matched pairs than runners x pairs ({expected})"
            )


def _void_incomplete_cells(cells: list[dict], rows: list[dict], args: argparse.Namespace) -> None:
    """A cell with a failed sample, unequal outputs or missing samples is VOID.

    Checked before judging and saving, so an invalid measurement is never a PASS a
    rerun could carry (Copilot ci_bench:694).
    """
    incomplete = {_cell(r) for r in rows if _incomplete(r, args)}
    for cell in cells:
        key = release_engagement.cell_key(cell["fixture"], cell["journey"], cell["rtt_ms"])
        if key in incomplete and cell["verdict"] != "VOID":
            cell["verdict"] = "VOID"
            cell["reasons"] = [
                *cell.get("reasons", []),
                "incomplete measurement (a failed sample, unequal outputs or missing samples)",
            ]


def _cell(row: dict) -> str:
    return release_engagement.cell_key(row["fixture"], row["journey"], row["rtt_ms"])


def _incomplete(row: dict, args: argparse.Namespace) -> bool:
    """A failed sample, unequal deployed outputs, or fewer samples than runners x pairs."""
    if row["base"]["errors"] or row["new"]["errors"]:
        return True
    if "oracle" in row and not row["oracle"]["equal"]:
        return True
    if str(args.shards).isdigit() and str(args.pairs).isdigit():
        expected = int(args.shards) * int(args.pairs)
        return any(row[side]["samples"] < expected for side in SIDES)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.benchmarks.ci_bench")
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("abab", help="interleaved base/new journey runs")
    run_parser.add_argument("--base-apm", required=True)
    run_parser.add_argument("--new-apm", required=True)
    run_parser.add_argument("--pairs", type=int, default=3)
    run_parser.add_argument("--fixtures", default="tree-10")
    run_parser.add_argument(
        "--journeys",
        default="install-noop,install-locked-warm,install-warm,install-frozen-warm",
    )
    run_parser.add_argument("--rtt", default="30")
    run_parser.add_argument("--out", default=str(REPO_ROOT / "build" / "abab"))
    run_parser.add_argument(
        "--profile", action="store_true", help="one cProfile run per cell on the new side"
    )
    run_parser.add_argument(
        "--no-work-counts",
        dest="work_counts",
        action="store_false",
        help="skip the untimed file-system work-count run per side",
    )
    run_parser.add_argument(
        "--trace-fresh",
        action="store_true",
        help="release cells (#6279): the fresh journeys carry the verdict-record trace",
    )
    run_parser.add_argument(
        "--population",
        choices=release_engagement.POPULATIONS,
        default="sha",
        help="how base/new were installed; binary skips the counted run (counts N/A)",
    )
    rep = sub.add_parser("report", help="merge shard JSON into a markdown table")
    rep.add_argument("root")
    rep.add_argument("--json", default=None)
    rep.add_argument("--base", default="?")
    rep.add_argument("--new", default="?")
    rep.add_argument("--shards", default="?")
    rep.add_argument("--pairs", default="?")
    rep.add_argument(
        "--control", default=None, help="the negative-control journey (instrument resolution)"
    )
    rep.add_argument(
        "--control-window",
        default=",".join(str(x) for x in DEFAULT_WINDOW),
        help="lo,hi: the control's paired p50 outside it makes the run VOID",
    )
    rep.add_argument(
        "--release",
        action="store_true",
        help="judge the release cells' entrypoint proof (#6279); a VOID cell fails the report",
    )
    rep.add_argument("--population", choices=release_engagement.POPULATIONS, default="sha")
    rep.add_argument(
        "--budget",
        default=None,
        help="T file: judge each release cell PASS/FAIL/INCONCLUSIVE (#6279); exit 3 = rerun once",
    )
    rep.add_argument(
        "--prior",
        default=None,
        help="the INCONCLUSIVE attempt-1 report JSON: this report is its one rerun",
    )
    args = parser.parse_args(argv)
    return abab(args) if args.command == "abab" else report(args)


if __name__ == "__main__":
    raise SystemExit(main())
