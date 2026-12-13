"""Car D v3: the frozen statistic and resolution script (QL C2/C3).

Usage: python3 car_d_compute_r.py <artifact-root> [--aa]

<artifact-root> holds the downloaded perf-bench shard artifacts (runs/<side>-<pair>/ and
runs/counts-<side>/ journeys-*.json). Prints one JSON object. With --aa (BASE vs BASE) it
reports R per row and per count key; without it, the verdict statistics per row.
Pairs are keyed by (runner shard, pair index), as tests/benchmarks/ci_bench.py does.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path

SIDES = ("base", "new")
KEYS = (
    "stat_calls", "lstat_calls", "scandir_calls", "realpath_calls", "open_reads",
    "files_written", "hash_objects", "lockfile_reads",
)


def band(ratios: list[float]) -> tuple[float, float] | None:
    """ci_bench.band: the 95% order-statistic band of the median."""
    ordered = sorted(ratios)
    n = len(ordered)
    if n == 0:
        return None
    lo = max(0, math.floor(n / 2 - 1.96 * math.sqrt(n) / 2))
    hi = min(n - 1, math.ceil(n / 2 + 1.96 * math.sqrt(n) / 2) - 1)
    return ordered[lo], ordered[hi]


def shard_of(path: Path, root: Path) -> str:
    parts = path.relative_to(root).parts
    return next((p for p in parts if p.startswith(("perf-bench-shard-", "shard-"))), "?")


def load(root: Path) -> tuple[dict, dict]:
    timed: dict = {}
    counts: dict = {}
    for path in sorted(root.rglob("journeys-*.json")):
        run_dir = path.parent.name
        shard = shard_of(path, root)
        for record in json.loads(path.read_text(encoding="utf-8"))["results"]:
            journey = record["journey"]
            if run_dir.startswith("counts-"):
                side = run_dir[len("counts-"):]
                fs = dict(record.get("fs") or {})
                fs["spawns"] = sum((record.get("spawns") or {}).values())
                counts.setdefault(journey, {}).setdefault(side, {})[shard] = (
                    None if record.get("error") else fs
                )
                continue
            side, _, pair = run_dir.partition("-")
            if side in SIDES:
                timed.setdefault(journey, {}).setdefault(side, {})[(shard, pair)] = record
    return timed, counts


def row_stats(sides: dict) -> dict:
    base, new = sides.get("base", {}), sides.get("new", {})
    ratios, missing = [], 0
    for key, b in base.items():
        n = new.get(key)
        bc = None if b.get("error") else b.get("cpu_p50_s")
        nc = None if (n is None or n.get("error")) else n.get("cpu_p50_s")
        if not bc or nc is None:
            missing += 1
            continue
        ratios.append(nc / bc)
    if not ratios:
        return {"pairs": 0, "missing": missing}
    p50 = statistics.median(ratios)
    lo, hi = band(ratios)
    return {
        "pairs": len(ratios),
        "missing": missing,
        "new_over_base_p50": round(p50, 4),
        "band": [round(lo, 4), round(hi, 4)],
        "x_base_over_new_p50": round(statistics.median([1 / r for r in ratios]), 4),
        "R": round(max(abs(p50 - 1), abs(lo - 1), abs(hi - 1)), 4),
    }


def key_spread(sides: dict) -> dict:
    out = {}
    for key in KEYS + ("spawns",):
        values, missing = [], 0
        for side in SIDES:
            for fs in sides.get(side, {}).values():
                if fs is None or key not in fs:
                    missing += 1
                else:
                    values.append(int(fs[key]))
        if not values:
            out[key] = {"R": None, "absent": True}  # not counted on this row: not judged
            continue
        out[key] = {
            "R": (max(values) - min(values)) if not missing else None,
            "missing": missing,
        }
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1])
    timed, counts = load(root)
    report = {"rows": {j: row_stats(s) for j, s in sorted(timed.items())}}
    if "--aa" in argv:
        report["count_keys"] = {j: key_spread(s) for j, s in sorted(counts.items())}
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
