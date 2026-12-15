"""The release budget's VOID rules (#6279): proof that the shipped entrypoint ran.

Every timed sample of a release cell must carry the verdict-record trace, which
only ``apm_cli.entrypoint`` prints, with the outcome its journey must produce:

- a fresh install (``install-cold``, ``install-cold-auth``, run with
  ``--trace-fresh``): ``attested``, a full install that wrote its record and did
  not replay;
- the first unchanged re-install (``install-noop``): ``recorded``;
- every later re-install (``install-noop-replay``): ``hit``, a replay.

A sample with no trace, or any other outcome, makes its cell VOID: a run that
bypassed the entrypoint (``python -m apm_cli.cli``, a binary frozen from
``cli.py``) cannot pass. A cell is VOID too when either side has fewer samples,
or fewer matched pairs, than runners x pairs.

A side with no sample at all is VOID even when the expected count is unknown.

File-system counts need the ``PYTHONPATH`` counter hook. A frozen binary never
loads it, so the binary population reports counts as N/A; a pip population
must show a non-empty, error-free counter log for both sides on every runner
that contributed to a release cell, or the cell is VOID.
"""

from __future__ import annotations

import json
from pathlib import Path

# Journey -> the verdict-record outcome every timed step of it must end with.
RULES = {
    "install-cold": "attested",
    "install-cold-auth": "attested",
    "install-noop": "recorded",
    "install-noop-replay": "hit",
}
POPULATIONS = ("sha", "pypi", "binary")
BINARY_COUNTS = (
    "N/A: a frozen binary does not load the PYTHONPATH counter hook, so its "
    "file-system counts are not measured"
)
SIDES = ("base", "new")
COUNTS_RUN = "counts-"


def engaged(outcome: str | None, token: str) -> bool:
    """Whether every step of one sample ends in *token* (steps join with "; ")."""
    steps = outcome.split("; ") if outcome else []
    return bool(steps) and all(step.split(", ")[-1].strip() == token for step in steps)


def shard_of(path: Path, root: Path) -> str:
    """The run and shard a run JSON sits under, e.g. ``run-2/perf-bench-shard-1``.

    The path from *root* down to the shard directory is kept, so two pooled
    workflow runs (the 30-pair rerun) never share a label; artifact layouts nest
    ``runs/`` below the shard. Labels are ``<shard>/<pair>``: split at the last ``/``.
    """
    parts = path.relative_to(root).parts
    index = next(
        (i for i, p in enumerate(parts) if p.startswith(("perf-bench-shard-", "shard-"))), None
    )
    if index is not None:
        return "/".join(parts[: index + 1])
    owner = path.parent.parent
    return "/".join(owner.relative_to(root).parts) or owner.name


def _counter_logs(root: Path) -> dict:
    """{(fixture, journey, rtt): {(side, runner shard): every counted record non-empty}}."""
    logs: dict = {}
    for path in sorted(root.rglob("journeys-*.json")):
        side = path.parent.name.removeprefix(COUNTS_RUN)
        if not path.parent.name.startswith(COUNTS_RUN) or side not in SIDES:
            continue
        shard = shard_of(path, root)
        for record in json.loads(path.read_text(encoding="utf-8"))["results"]:
            key = (record["fixture"], record["journey"], record["rtt_ms"])
            ok = bool(record.get("fs")) and not record.get("error")
            runs = logs.setdefault(key, {})
            runs[(side, shard)] = runs.get((side, shard), True) and ok
    return logs


def _counted(sides: dict, runs: dict) -> bool:
    """Both sides counted, non-empty, on every runner that timed or counted this cell."""
    runners = {label.rsplit("/", 1)[0] for side in SIDES for label, _ in sides.get(side, [])}
    runners |= {shard for _side, shard in runs}
    return bool(runners) and all(runs.get((side, r)) for side in SIDES for r in runners)


def duplicate_labels(sides: dict) -> list[str]:
    """Why a cell's runner/pair labels are ambiguous: a label seen twice on one side.

    The one owner of this rule: ``ci_bench._ratios`` pairs nothing for such a cell,
    and ``evaluate`` makes it VOID with this reason.
    """
    reasons = []
    for side in SIDES:
        labels = [p for p, _ in sides.get(side, [])]
        if dupes := sorted({p for p in labels if labels.count(p) > 1}):
            reasons.append(f"{side}: duplicate pair labels ({', '.join(dupes)})")
    return reasons


def _side_void(token: str, records: list[dict], expected: int | None) -> str:
    samples = [s for r in records if not r.get("error") for s in r.get("samples", [])]
    if not samples:
        return "no samples"
    bad = [s.get("replay") or "untraced" for s in samples if not engaged(s.get("replay"), token)]
    if bad:
        return f"{len(bad)}/{len(samples)} samples not '{token}' (first: {bad[0]})"
    if expected is not None and len(samples) < expected:
        return f"{len(samples)} samples < {expected}"
    return ""


def evaluate(cells: dict, root: Path, population: str, expected: int | None) -> list[dict]:
    """One row per release cell in *cells* (ci_bench._load): VALID or VOID with reasons."""
    logs = _counter_logs(root) if population != "binary" else {}
    rows = []
    for key, sides in sorted(cells.items()):
        token = RULES.get(key[1])
        if token is None:
            continue
        reasons = []
        for side in SIDES:
            why = _side_void(token, [r for _, r in sides.get(side, [])], expected)
            if why:
                reasons.append(f"{side}: {why}")
        reasons += duplicate_labels(sides)
        base_pairs = {p for p, r in sides.get("base", []) if not r.get("error")}
        # Distinct labels: a duplicated record of one pair never counts as more pairs.
        pairs = len({p for p, r in sides.get("new", []) if not r.get("error")} & base_pairs)
        if pairs == 0 or (expected is not None and pairs < expected):
            reasons.append(f"{pairs} matched pairs < {expected or 1}")
        if population == "binary":
            counts = BINARY_COUNTS
        elif _counted(sides, logs.get(key, {})):
            counts = "measured"
        else:
            counts = "missing"
            reasons.append("empty or missing counter log")
        rows.append(
            {
                "fixture": key[0],
                "journey": key[1],
                "rtt_ms": key[2],
                "rule": token,
                "pairs": pairs,
                "counts": counts,
                "verdict": "VOID" if reasons else "VALID",
                "reasons": reasons,
            }
        )
    return rows


def render(rows: list[dict], population: str) -> list[str]:
    lines = [
        "",
        f"### Release engagement (#6279; population: {population})",
        "",
        "| fixture | journey | rtt ms | every sample ends | matched pairs | counts | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        why = f" ({'; '.join(r['reasons'])})" if r["reasons"] else ""
        lines.append(
            f"| {r['fixture']} | {r['journey']} | {r['rtt_ms']:g} | {r['rule']} | {r['pairs']} "
            f"| {r['counts']} | {r['verdict']}{why} |"
        )
    if not rows:
        lines.append("| - | no release cell in this run | - | - | - | - | VOID |")
    return lines
