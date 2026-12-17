"""The release budget (#6279): VOID unless the shipped entrypoint ran, then the judge.

Every timed sample of a release cell must carry the verdict-record trace, which
only ``apm_cli.entrypoint`` prints, with the outcome its journey must produce:

- a fresh install (``install-cold``, ``install-cold-auth``, run with
  ``--trace-fresh``): ``attested``, a full install that wrote its record and did
  not replay. The token install (``install-cold-auth``) may also end with
  ``no attestation (printed: [!] github-auth-first is enabled...)``: that
  warning keeps the run from attesting, and the line still proves the entrypoint
  ran. Any other ``no attestation`` reason is VOID;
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
import math
import re
from pathlib import Path

# The trace of a token install that printed its github-auth-first warning
# (apm_cli.install.verdict_record._settle): byte-matched as a prefix, closed by ")".
AUTH_FIRST_UNATTESTED = "no attestation (printed: [!] github-auth-first is enabled"
_PREFIX_OUTCOMES = frozenset({AUTH_FIRST_UNATTESTED})

# Journey -> the verdict-record outcomes one of which every timed step must end with.
RULES = {
    "install-cold": ("attested",),
    "install-cold-auth": ("attested", AUTH_FIRST_UNATTESTED),
    "install-noop": ("recorded",),
    "install-noop-replay": ("hit",),
}
POPULATIONS = ("sha", "pypi", "binary")
# The release cells every budget run must measure, whatever the T file calibrates
# (perf-release-budget.yml runs --fixtures tree-10 --rtt 30): one missing is VOID.
REQUIRED_FIXTURE, REQUIRED_RTT_MS = "tree-10", 30
BINARY_COUNTS = (
    "N/A: a frozen binary does not load the PYTHONPATH counter hook, so its "
    "file-system counts are not measured"
)
SIDES = ("base", "new")
COUNTS_RUN = "counts-"


def _ends_with(step: str, token: str) -> bool:
    """Whether the last outcome of one step (outcomes join with ", ") is *token*."""
    tail = r"[^()]*\)" if token in _PREFIX_OUTCOMES else ""
    return re.search(rf"(?:^|, ){re.escape(token)}{tail}$", step.strip()) is not None


def engaged(outcome: str | None, tokens: str | tuple[str, ...]) -> bool:
    """Whether every step of one sample ends in one of *tokens* (steps join with "; ")."""
    tokens = (tokens,) if isinstance(tokens, str) else tokens
    steps = outcome.split("; ") if outcome else []
    return bool(steps) and all(any(_ends_with(step, t) for t in tokens) for step in steps)


def rule_text(tokens: tuple[str, ...]) -> str:
    """The rule as the release table names it."""
    return " or ".join(f"{t}...)" if t in _PREFIX_OUTCOMES else t for t in tokens)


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


def _side_void(token: tuple[str, ...], records: list[dict], expected: int | None) -> str:
    samples = [s for r in records if not r.get("error") for s in r.get("samples", [])]
    if not samples:
        return "no samples"
    bad = [s.get("replay") or "untraced" for s in samples if not engaged(s.get("replay"), token)]
    if bad:
        return f"{len(bad)}/{len(samples)} samples not '{rule_text(token)}' (first: {bad[0]})"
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
                "rule": rule_text(token),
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


# -- the budget judge (#6279; scripts/perf/release-budget-6279-spec.md, step 3) ------

# A cell whose A/A noise needs a looser bar than this is reported, never gated.
T_CAP = 0.15
# PASS needs the 95% band's upper end within 1+T plus this slack.
BAND_SLACK = 0.01


class BudgetError(ValueError):
    """A budget file or a rerun that the judging rule refuses."""


def cell_key(fixture: str, journey: str, rtt_ms: float) -> str:
    return f"{fixture}/{journey}/{rtt_ms:g}"


REQUIRED_CELLS = tuple(cell_key(REQUIRED_FIXTURE, j, REQUIRED_RTT_MS) for j in RULES)


def load_budget(path: Path) -> dict:
    """``{"population", "gated": {cell: T}, "reported": [cell], "required": [cell]}``.

    T is a fraction (0.05). ``required`` is always :data:`REQUIRED_CELLS`: the
    release cells a run must measure, whatever the file calibrates.
    """
    budget = parse_budget(json.loads(path.read_text(encoding="utf-8")), str(path))
    return {**budget, "required": list(REQUIRED_CELLS)}


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_budget(data: object, source: str = "budget") -> dict:
    """A decoded T file; a T that is not a finite number >= 0 (NaN, inf, a bool) is refused."""
    if not isinstance(data, dict):
        raise BudgetError(f"{source}: a T file must be a JSON object, not {type(data).__name__}")
    gated = data.get("gated", {})
    reported = data.get("reported", [])
    if not isinstance(gated, dict) or not isinstance(reported, list):
        raise BudgetError(f"{source}: 'gated' must map cells to T and 'reported' list cells")
    if any(not isinstance(cell, str) for cell in reported):
        raise BudgetError(f"{source}: every 'reported' entry must be a cell name string")
    bad = [k for k, t in gated.items() if not _finite(t) or t < 0]
    if bad:
        raise BudgetError(f"{source}: T must be a finite number >= 0 (cells: {', '.join(bad)})")
    return {
        "population": data.get("population"),
        "gated": {k: float(t) for k, t in sorted(gated.items())},
        "reported": sorted(reported),
    }


def check_rerun(prior: dict | None, budget: dict, comparison: dict | None = None) -> None:
    """Exactly one rerun, of an attempt-1 report with a rerunnable cell, under the same T.

    With *comparison* (base, new, population), the prior must record the same one:
    a settled verdict from another release comparison is never carried.
    """
    if prior is None:
        return
    if comparison is not None and prior.get("comparison") != comparison:
        raise BudgetError(
            f"the rerun must compare the same releases as attempt 1: "
            f"{prior.get('comparison')} is not {comparison}"
        )
    if prior.get("attempt") != 1:
        raise BudgetError(f"only one rerun: the prior report is attempt {prior.get('attempt')}")
    if not prior.get("rerun"):
        raise BudgetError("no cell of the prior report is INCONCLUSIVE: a rerun is refused")
    if prior.get("thresholds") != budget:
        raise BudgetError("the rerun must use the prior report's T file unchanged")


def _first_verdict(row: dict, t: float) -> tuple[str, str, bool]:
    p50, band = row.get("paired_new_over_base"), row.get("paired_band")
    bar, upper_bar = round(1 + t, 4), round(1 + t + BAND_SLACK, 4)
    if not _finite(p50) or not band or not all(_finite(b) for b in band):
        return "VOID", "no finite paired ratio", False
    if p50 > bar:
        return "FAIL", f"p50 {p50:.4f} > {bar:.4f}", False
    if band[1] <= upper_bar:
        return "PASS", "", False
    return "INCONCLUSIVE", f"band upper {band[1]:.4f} > {upper_bar:.4f}: rerun once", True


def _rerun_verdict(row: dict, t: float, earlier: dict) -> tuple[str, str, bool]:
    p50, need = row.get("paired_new_over_base"), 2 * earlier["pairs"]
    if not _finite(p50) or row.get("paired_n", 0) < need:
        return "VOID", f"rerun has {row.get('paired_n', 0)} pairs < {need}", False
    bar = round(1 + t, 4)
    if p50 > bar:
        return "FAIL", f"rerun p50 {p50:.4f} > {bar:.4f} (final)", False
    return "PASS", f"rerun p50 {p50:.4f} <= {bar:.4f} (final)", False


def _cell_verdict(
    key: str, engaged_row: dict, row: dict, context: dict, earlier: dict | None
) -> tuple[str, str, bool]:
    budget = context["budget"]
    t = budget["gated"].get(key)
    if engaged_row["verdict"] == "VOID":
        return "VOID", "; ".join(engaged_row["reasons"]), False
    if context["instrument"] != "VALID":
        return "VOID", f"instrument {context['instrument']}", False
    if budget["population"] not in (None, context["population"]):
        return "INCONCLUSIVE", f"T is for population {budget['population']}", False
    if key in budget["reported"] or (t is not None and t > T_CAP):
        return "REPORTED", "reported, not gated", False
    if t is None:
        return "INCONCLUSIVE", "no T for this cell (calibration pending)", False
    if context["attempt"] == 1:
        return _first_verdict(row, t)
    if earlier is None:
        return "VOID", "cell absent from attempt 1", False
    return _rerun_verdict(row, t, earlier)


def _measured(key: str, row: dict, verdict: tuple[str, str, bool], t: float | None) -> dict:
    reason_verdict, reason, rerunnable = verdict
    return {
        "cell": key,
        "t": t,
        "p50": row.get("paired_new_over_base"),
        "band": row.get("paired_band"),
        "pairs": row.get("paired_n", 0),
        "verdict": reason_verdict,
        "reason": reason,
        "rerunnable": rerunnable,
    }


def _unmeasured_verdict(key: str, budget: dict, earlier: dict | None) -> tuple[str, str, bool]:
    if key in budget.get("required", ()):
        return "VOID", "required release cell not measured in this run", False
    t = budget["gated"].get(key)
    if earlier is None and (key in budget["reported"] or t is None or t > T_CAP):
        return "REPORTED", "reported, not gated; not measured in this run", False
    return "VOID", "required cell not measured in this run", False


def judge(
    rows: list[dict],
    engagement: list[dict],
    budget: dict,
    instrument: str,
    population: str,
    prior: dict | None = None,
    comparison: dict | None = None,
) -> dict:
    """Per release cell: PASS, FAIL, INCONCLUSIVE, REPORTED or VOID against its T.

    *rows* are ``ci_bench.summarize`` rows (the paired ABAB CPU ratio p50 and its
    95% band), *engagement* is ``evaluate``'s table, and *prior* the attempt-1
    result when this report is its one rerun. Every measured, budgeted or attempt-1
    cell is judged: a required cell with no measurement is VOID, and on the rerun a
    settled attempt-1 cell is carried whole (verdict and numbers); only its
    rerunnable cells are judged again.
    """
    by_cell = {cell_key(r["fixture"], r["journey"], r["rtt_ms"]): r for r in rows}
    engaged = {cell_key(e["fixture"], e["journey"], e["rtt_ms"]): e for e in engagement}
    earlier = {c["cell"]: c for c in prior["cells"]} if prior else {}
    context = {
        "budget": budget,
        "instrument": instrument,
        "population": population,
        "attempt": 2 if prior else 1,
    }
    roster = list(engaged)
    # The required roster is constant: a T file with no calibration ("gated": {})
    # never drops an unmeasured release cell from judgement (Copilot :359).
    required = {*budget.get("required", ()), *budget["gated"], *budget["reported"], *earlier}
    roster += sorted(required - set(engaged))
    cells = []
    for key in roster:
        settled = earlier.get(key)
        if settled is not None and not settled.get("rerunnable"):
            reason = f"attempt 1 is final ({settled['verdict']})"
            cells.append({**settled, "reason": reason, "rerunnable": False, "carried": True})
        elif key not in engaged:
            verdict = _unmeasured_verdict(key, budget, settled)
            cells.append(_measured(key, {}, verdict, budget["gated"].get(key)))
        else:
            row = by_cell.get(key, {})
            verdict = _cell_verdict(key, engaged[key], row, context, settled)
            cells.append(_measured(key, row, verdict, budget["gated"].get(key)))
    return {
        "attempt": context["attempt"],
        "comparison": comparison,
        "thresholds": budget,
        "cells": cells,
        "rerun": any(c["rerunnable"] for c in cells),
    }


def carried(result: dict | None) -> set[str]:
    """The cells a rerun carried from attempt 1: their new samples are never checked."""
    return {c["cell"] for c in (result or {}).get("cells", []) if c.get("carried")}


def budget_exit(result: dict) -> int:
    """0 every cell PASS or REPORTED; 3 one rerun is due; 1 otherwise."""
    verdicts = {c["verdict"] for c in result["cells"]}
    if not verdicts or verdicts & {"FAIL", "VOID"}:
        return 1
    if result["rerun"]:
        return 3
    return 0 if verdicts <= {"PASS", "REPORTED"} else 1


def render_budget(result: dict) -> list[str]:
    lines = [
        "",
        f"### Release budget (#6279; attempt {result['attempt']})",
        "",
        "PASS: paired CPU p50 <= 1+T and its 95% band upper <= 1+T+1%. FAIL: p50 > 1+T "
        "(final). Otherwise INCONCLUSIVE: one whole-matrix rerun at twice the pairs, "
        "whose p50 is final. VOID and a missing T are never PASS.",
        "",
        "| cell | T | paired new/base p50 | 95% band | pairs | verdict |",
        "|---|---|---|---|---|---|",
    ]
    for c in result["cells"]:
        t = "-" if c["t"] is None else f"{c['t']:.1%}"
        p50 = "-" if c["p50"] is None else f"{c['p50']:.3f}"
        band = "-" if not c["band"] else f"[{c['band'][0]:.3f}, {c['band'][1]:.3f}]"
        why = f" ({c['reason']})" if c["reason"] else ""
        lines.append(f"| {c['cell']} | {t} | {p50} | {band} | {c['pairs']} | {c['verdict']}{why} |")
    if result["rerun"]:
        lines += ["", "**INCONCLUSIVE: rerun the whole matrix once, with `--prior` this JSON.**"]
    return lines
