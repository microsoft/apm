"""Markdown summary of an AX CI run: array proof, P/F/N-A, cost.

``python -m tests.lifecycle.generator.axes_summary RESULTS_DIR [--shards N]``
reads every ``*.jsonl`` the shards wrote and prints the array digest, the
coverage proof with its named constraints, PASS/FAIL/N-A for the family and
for every named triple, the red rows (candidate bugs) and the cost.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from tests.lifecycle.generator import axes
from tests.lifecycle.generator.factors import AXES_TRIPLES

_STATUSES = ("PASS", "FAIL", "N/A")


def load(directory: Path) -> list[dict]:
    records = []
    for path in sorted(directory.rglob("*.jsonl")):
        records.extend(json.loads(line) for line in path.read_text().splitlines() if line)
    return records


def load_selection(directory: Path) -> tuple[set[str], bool, int] | None:
    """The row ids the shards selected, whether any was narrowed, and the shard count.

    ``None`` when no shard recorded a selection (the whole array is expected).
    """
    files = sorted(directory.rglob("selected-*.json"))
    if not files:
        return None
    ids: set[str] = set()
    narrowed = False
    for path in files:
        selection = json.loads(path.read_text(encoding="utf-8"))
        ids.update(selection["ids"])
        narrowed = narrowed or bool(selection["narrowed"])
    return ids, narrowed, len(files)


def _triple_status(records: list[dict], names: tuple[str, ...]) -> Counter:
    """Per triple combination: FAIL if any row failed, PASS if one passed, else N/A."""
    combos: dict[tuple[str, ...], set[str]] = {}
    for record in records:
        combos.setdefault(tuple(record["cell"][n] for n in names), set()).add(record["status"])
    return Counter(
        "FAIL" if "FAIL" in seen else "PASS" if "PASS" in seen else "N/A"
        for seen in combos.values()
    )


def render(
    records: list[dict],
    shards: int | None,
    selection: tuple[set[str], bool, int] | None = None,
) -> str:
    report = axes.report()
    lines = [
        "## AX lifecycle axes",
        "",
        f"- array digest `{report['digest']}`, {report['rows']} rows, {len(records)} ran",
    ]
    array_ids = {row.id for row in axes.rows()}
    narrowed = selection is not None and selection[1]
    # A whole-array run expects every array row, so a shard lost before it
    # recorded its selection still shows up as missing rows.
    expected = selection[0] if narrowed else array_ids | (selection[0] if selection else set())
    reported = {record["id"] for record in records}
    missing = sorted(expected - reported)
    if missing:
        lines.append(
            f"- [x] {len(missing)} selected rows did not report (a shard was lost): NOT a pass"
        )
    if selection is not None and shards and selection[2] < shards:
        lines.append(
            f"- [x] {shards - selection[2]} of {shards} shards recorded no selection: NOT a pass"
        )
    if narrowed:
        lines.append(
            f"- [i] narrowed run: {len(expected)} rows selected, "
            f"{len(array_ids - expected)} array rows not selected on purpose"
        )
    lines += [
        "",
        "### Coverage proof",
        "",
        "| kind | total | covered | excluded |",
        "|---|---|---|---|",
    ]
    for kind, entry in report["requirements"].items():
        excluded = ", ".join(f"{n}: {c}" for n, c in entry["excluded"].items()) or "-"
        lines.append(f"| {kind} | {entry['total']} | {entry['covered']} | {excluded} |")
    proof = axes.verify_coverage(axes.build())
    lines.append("")
    lines.append(
        "[+] every requirement covered or excluded by a named constraint"
        if not proof
        else f"[x] {len(proof)} requirements uncovered"
    )
    lines += ["", "Constraints:", ""]
    lines += [f"- `{name}`: {reason}" for name, reason in report["constraints"].items()]
    status = Counter(record["status"] for record in records)
    lines += ["", "### Results", "", "| scope | PASS | FAIL | N/A |", "|---|---|---|---|"]
    lines.append("| AX rows | " + " | ".join(str(status[s]) for s in _STATUSES) + " |")
    for name, names in AXES_TRIPLES.items():
        counts = _triple_status(records, names)
        label = f"{name} {' x '.join(names)} (combos)"
        lines.append(f"| {label} | " + " | ".join(str(counts[s]) for s in _STATUSES) + " |")
    unasserted = [r["id"] for r in records if r["status"] == "PASS" and not r["asserted"]]
    if unasserted:
        lines.append(f"\n[x] PASS rows with no oracle: {', '.join(unasserted)}")
    reds = [r for r in records if r["status"] == "FAIL"]
    if reds:
        lines += ["", "### Red rows (candidate bugs)", ""]
        for record in reds:
            cell = " ".join(f"{k}={v}" for k, v in record["cell"].items())
            lines.append(f"- `{record['id']}` `{' '.join(record['command'])}` {cell}")
            lines += [f"  - {problem[:300]}" for problem in record["problems"][:3]]
    nas = Counter(r["reason"] for r in records if r["status"] == "N/A")
    if nas:
        lines += ["", "### N/A reasons", ""]
        lines += [f"- {count} x {reason}" for reason, count in nas.most_common()]
    seconds = sorted(record["seconds"] for record in records)
    if seconds:
        total = sum(seconds)
        mean = total / len(seconds)
        p95 = seconds[min(len(seconds) - 1, int(len(seconds) * 0.95))]
        lines += [
            "",
            "### Cost",
            "",
            f"- row seconds: total {total:.0f}, mean {mean:.1f}, p95 {p95:.1f}, max {seconds[-1]:.1f}",
            f"- projected full array: {mean * report['rows'] / 60:.1f} runner-minutes of rows",
        ]
        if shards:
            lines.append(
                f"- projected wall per shard at {shards} shards: "
                f"{mean * report['rows'] / shards / 60:.1f} min (+ ~2 min setup)"
            )
    return "\n".join(lines) + "\n"


def compare(records: list[dict], baseline: list[dict]) -> str:
    """Per-row outcome of the run against a baseline run (e.g. train vs main)."""
    base = {record["id"]: record["status"] for record in baseline}
    head = {record["id"]: record["status"] for record in records}
    buckets: dict[str, list[str]] = {}
    for row_id in sorted(set(base) | set(head)):
        before, after = base.get(row_id, "-"), head.get(row_id, "-")
        if before == "PASS" and after == "FAIL":
            bucket = "REGRESSION (PASS on baseline, FAIL here)"
        elif before == "FAIL" and after == "PASS":
            bucket = "fixed here (FAIL on baseline, PASS here)"
        else:
            bucket = f"{before} -> {after}"
        buckets.setdefault(bucket, []).append(row_id)
    lines = ["### Baseline comparison", "", "| baseline -> this run | rows |", "|---|---|"]
    lines += [f"| {bucket} | {len(ids)} |" for bucket, ids in sorted(buckets.items())]
    for bucket, ids in sorted(buckets.items()):
        if bucket.startswith(("REGRESSION", "fixed")):
            lines += ["", f"{bucket}: " + ", ".join(f"`{row_id}`" for row_id in ids)]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.lifecycle.generator.axes_summary")
    parser.add_argument("results", type=Path)
    parser.add_argument("--shards", type=int)
    parser.add_argument("--baseline", type=Path, help="results of a baseline run to compare")
    args = parser.parse_args(argv)
    records = load(args.results)
    print(render(records, args.shards, load_selection(args.results)))
    if args.baseline:
        print(compare(records, load(args.baseline)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
