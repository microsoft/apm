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
import statistics
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.benchmarks import journeys  # noqa: E402

SIDES = ("base", "new")


def abab(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    apms = {"base": args.base_apm, "new": args.new_apm}
    failed = 0
    if args.profile:
        failed |= journeys.main(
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
    for pair in range(args.pairs):
        order = SIDES if pair % 2 == 0 else tuple(reversed(SIDES))
        for side in order:
            print(f"[>] pair {pair + 1}/{args.pairs} side {side}", flush=True)
            failed |= journeys.main(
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
                    "--max-load",
                    "1000000",
                    "--load-wait-min",
                    "0",
                    "--work",
                    str(out / "work" / side),
                    "--out",
                    str(out / "runs" / f"{side}-{pair:02d}"),
                ]
            )
    # Deterministic work counts (fs counters add CPU): one run per side, after every
    # timed sample, into runs/counts-<side>, which the timing report never reads.
    for side in SIDES:
        failed |= journeys.main(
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
                "--max-load",
                "1000000",
                "--load-wait-min",
                "0",
                "--work",
                str(out / "work" / f"counts-{side}"),
                "--out",
                str(out / "runs" / f"counts-{side}"),
            ]
        )
    return 1 if failed else 0


def _shard_of(path: Path, root: Path) -> str:
    """The shard directory a run JSON sits under (artifact layouts nest ``runs/``)."""
    parts = path.relative_to(root).parts
    shard = next((p for p in parts if p.startswith(("perf-bench-shard-", "shard-"))), None)
    return shard if shard is not None else path.parent.parent.name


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


def _total(counts: dict | None) -> int | None:
    return None if counts is None else sum(counts.values())


def _cpu(record: dict) -> float | None:
    return None if record.get("error") else record.get("cpu_p50_s")


def _wall(record: dict) -> float | None:
    return None if record.get("error") else record.get("p50_s")


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 4) if values else None


def _paired(sides: dict, metric) -> float | None:
    """Median of the per-pair new/base ratios of *metric*."""
    base_by_pair = {p: metric(r) for p, r in sides.get("base", [])}
    ratios = [
        new / base_by_pair[p]
        for p, r in sides.get("new", [])
        if (new := metric(r)) is not None and base_by_pair.get(p)
    ]
    return _median(ratios)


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
        row["paired_wall_new_over_base"] = _paired(sides, _wall)
        if any("oracle" in r for side in sides.values() for _, r in side):
            row["oracle"] = _oracle(sides)
        engagement = _engagement(sides)
        if any(engagement.values()):
            row["engagement"] = engagement
        rows.append(row)
    return rows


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


def render(rows: list[dict], meta: dict) -> str:
    lines = [
        "## Perf bench: base vs new (CPU user+sys incl. children; counts)",
        "",
        f"base `{meta.get('base', '?')}` -> new `{meta.get('new', '?')}`; "
        f"{meta.get('shards', '?')} runners x {meta.get('pairs', '?')} interleaved pairs. "
        "Wall is modeled-RTT wall: evidence for network-bound journeys only.",
        "",
        "| fixture | journey | rtt ms | base CPU p50 s | new CPU p50 s | speedup x | "
        "CPU removed | paired new/base | wall p50 s base->new | paired wall | "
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
        paired = row["paired_new_over_base"]
        wall = row.get("paired_wall_new_over_base")
        lines.append(
            f"| {row['fixture']} | {row['journey']} | {row['rtt_ms']:g} "
            f"| {journeys._cell(b['cpu_p50_s'])} | {journeys._cell(n['cpu_p50_s'])} "
            f"| {speedup} | {removed} | {'-' if paired is None else f'{paired:.3f}'} "
            f"| {_change(b.get('wall_p50_s'), n.get('wall_p50_s'))} "
            f"| {'-' if wall is None else f'{wall:.3f}'} "
            f"| {b['requests']}->{n['requests']} "
            f"| {_change(b.get('round_trips'), n.get('round_trips'))} "
            f"| {_change(b.get('connects'), n.get('connects'))} | {b['spawns']}->{n['spawns']} "
            f"| {b['samples']}/{n['samples']} | {b['errors']}/{n['errors']} |"
        )
    lines += _render_oracles(rows) + _render_comparators(rows) + _render_engagement(rows)
    return "\n".join(lines) + "\n"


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
    total = sum(tally.values())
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
    print(render(rows, meta), end="")
    if args.json:
        Path(args.json).write_text(
            json.dumps({"meta": meta, "rows": rows}, indent=2) + "\n", encoding="utf-8"
        )
    return 1 if not rows or any(_incomplete(r, args) for r in rows) else 0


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
    rep = sub.add_parser("report", help="merge shard JSON into a markdown table")
    rep.add_argument("root")
    rep.add_argument("--json", default=None)
    rep.add_argument("--base", default="?")
    rep.add_argument("--new", default="?")
    rep.add_argument("--shards", default="?")
    rep.add_argument("--pairs", default="?")
    args = parser.parse_args(argv)
    return abab(args) if args.command == "abab" else report(args)


if __name__ == "__main__":
    raise SystemExit(main())
