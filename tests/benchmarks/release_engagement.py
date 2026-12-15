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

File-system counts need the ``PYTHONPATH`` counter hook. A frozen binary never
loads it, so the binary population reports counts as N/A; a pip population
must show a non-empty counter log for every release cell, or the cell is VOID.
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


def _counter_logs(root: Path) -> dict:
    """{(fixture, journey, rtt): [non-empty fs log per counted record]}."""
    logs: dict = {}
    for path in sorted(root.rglob("journeys-*.json")):
        side = path.parent.name.removeprefix(COUNTS_RUN)
        if not path.parent.name.startswith(COUNTS_RUN) or side not in SIDES:
            continue
        for record in json.loads(path.read_text(encoding="utf-8"))["results"]:
            key = (record["fixture"], record["journey"], record["rtt_ms"])
            logs.setdefault(key, []).append(bool(record.get("fs")) and not record.get("error"))
    return logs


def _side_void(token: str, records: list[dict], expected: int | None) -> str:
    samples = [s for r in records if not r.get("error") for s in r.get("samples", [])]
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
        base_pairs = {p for p, r in sides.get("base", []) if not r.get("error")}
        pairs = sum(1 for p, r in sides.get("new", []) if not r.get("error") and p in base_pairs)
        if expected is not None and pairs < expected:
            reasons.append(f"{pairs} matched pairs < {expected}")
        if population == "binary":
            counts = BINARY_COUNTS
        elif logs.get(key) and all(logs[key]):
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
