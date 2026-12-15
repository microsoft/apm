"""``release-proof.json``: the durable evidence record of one real-harness run (#5752).

A run's ``cell.json`` files and ``cells.json`` counts expire with the 14-day
workflow artifacts. This module folds them into one record that is kept beyond
that: uploaded with long retention and, for a maintainer-selected release
candidate, attached to that release. The record names the APM artifact under
test (``candidate.py``: ``main`` or a verified microsoft/apm release asset), the
run, and per cell the harness version, the format of what was loaded, the
scope, the trust and policy conditions, what the harness reported and an
evidence state.

Evidence states (only ``full-load`` is a load):

``full-load``     a session reported the load (LOADS on session evidence);
``listing-only``  LOADS, but only from a harness list command (configured);
``partial``       some load signals, not all;
``not-loaded``    the harness did not load it (expected or not);
``refused``       APM refused the install, as expected for that cell;
``blocked``       no credential: the cell could not run;
``unobserved``    a hypothesis row (expected.json ``basis``), never credited;
``skipped``       the host may not run the cell (strict policy guard);
``error``         the cell could not reach a verdict;
``missing``       expected by expected.json, but the run produced no cell.

``status`` reads a kept record later: evidence whose logs are past their
artifact expiry is reported ``expired``; the record's verdicts stay as recorded.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections import Counter
from pathlib import Path

SCHEMA = "apm-release-proof/1"
EVIDENCE_RETENTION_DAYS = 14
_STATE = {
    "BLOCKED": "blocked",
    "PARTIAL": "partial",
    "ERROR": "error",
    "REFUSED": "refused",
    "SKIPPED": "skipped",
    "DOES NOT LOAD": "not-loaded",
}
# Cells whose LOADS rests on a harness list command alone (#5751: configured, not loaded).
_LISTING_ONLY_ENVS = frozenset({"collision-distinct", "collision-same"})


def evidence_state(row: dict, want: dict | None) -> str:
    """The evidence state of one cell; only a session-backed LOADS is ``full-load``."""
    if want is not None and want.get("basis"):
        return "unobserved"
    verdict = row.get("verdict", "")
    if verdict != "LOADS":
        return _STATE.get(verdict, "error")
    if row.get("harness") == "copilot" and row.get("env") in _LISTING_ONLY_ENVS:
        return "listing-only"
    return "full-load"


def conditions(row: dict) -> dict:
    """Trust, policy and cache conditions of a cell, from its own record."""
    env = str(row.get("env", ""))
    policy = (row.get("policy") or {}).get("content")
    cell = str(row.get("cell", ""))
    return {
        "env": env,
        "trust": "untrusted" if env.endswith("untrusted") else "trusted",
        "policy": env.removeprefix("strict-") if env.startswith("strict-") else "none",
        "managed_settings": policy,
        "cache": cell.rsplit("-", 1)[1] if env.startswith("strict-") else None,
    }


def _cell_entry(row: dict, want: dict | None) -> dict:
    return {
        "cell": row["cell"],
        "harness": row.get("harness"),
        "harness_version": row.get("harness_version"),
        "format": row.get("fixture"),
        "scope": row.get("scope"),
        "conditions": conditions(row),
        "verdict": row.get("verdict"),
        "expected": (want or {}).get("verdict"),
        "evidence": evidence_state(row, want),
        "reported": {"reason": row.get("reason"), "signals": row.get("signals") or {}},
        "packed_plugins": row.get("packed_plugins") or {},
    }


def load_cells(evidence_dirs: list[Path]) -> tuple[dict[str, dict], list[dict]]:
    """Every ``cell.json`` and every ``cells.json`` under the downloaded evidence."""
    cells: dict[str, dict] = {}
    runs: list[dict] = []
    for root in evidence_dirs:
        for path in sorted(root.rglob("cell.json")):
            row = json.loads(path.read_text(encoding="utf-8"))
            cells[row["cell"]] = row
        for path in sorted(root.rglob("cells.json")):
            runs.append({"evidence": path.parent.name, **json.loads(path.read_text("utf-8"))})
    return cells, runs


def build(
    evidence_dirs: list[Path],
    expected: dict[str, dict],
    *,
    candidate: dict,
    harnesses: list[str],
    env: dict[str, str] | None = None,
    now: dt.datetime | None = None,
    lanes: dict[str, Path | None] | None = None,
) -> dict:
    """The release-proof record of one run (see the module doc)."""
    env = dict(os.environ) if env is None else env
    now = now or dt.datetime.now(dt.UTC)
    cells, runs = load_cells(evidence_dirs)
    wanted = sorted(c for c in expected if c.split("-", 1)[0] in harnesses)
    entries = [_cell_entry(cells[c], expected[c]) for c in wanted if c in cells]
    entries += [
        {
            "cell": c,
            "harness": c.split("-", 1)[0],
            "expected": expected[c]["verdict"],
            "verdict": None,
            "evidence": "missing",
        }
        for c in wanted
        if c not in cells
    ]
    entries += [
        {**_cell_entry(row, None), "evidence": "error", "expected": None}
        for c, row in sorted(cells.items())
        if c not in expected
    ]
    server, repo = env.get("GITHUB_SERVER_URL", ""), env.get("GITHUB_REPOSITORY", "")
    run_id = env.get("GITHUB_RUN_ID")
    expires = now + dt.timedelta(days=EVIDENCE_RETENTION_DAYS)
    return {
        "schema": SCHEMA,
        "lane": "real-harness (#5197)",
        "generated_at": now.isoformat(timespec="seconds"),
        "run": {
            "id": run_id,
            "attempt": env.get("GITHUB_RUN_ATTEMPT"),
            "sha": env.get("GITHUB_SHA"),
            "ref": env.get("GITHUB_REF"),
            "event": env.get("GITHUB_EVENT_NAME"),
            "url": f"{server}/{repo}/actions/runs/{run_id}" if run_id and server else None,
        },
        "candidate": candidate,
        "evidence_logs": {
            "artifacts": "real-harness-<harness>-<version>-<os>",
            "retention_days": EVIDENCE_RETENTION_DAYS,
            "expires_at": expires.isoformat(timespec="seconds"),
        },
        "harnesses": harnesses,
        "runs": runs,
        "counts": dict(sorted(Counter(e["evidence"] for e in entries).items())),
        "cells": sorted(entries, key=lambda e: e["cell"]),
        "lanes": {
            name: (json.loads(path.read_text("utf-8")) if path and path.is_file() else "missing")
            for name, path in (lanes or {"lane2": None, "lane3": None}).items()
        },
    }


def status(record: dict, now: dt.datetime | None = None) -> dict:
    """Read a kept record: are its evidence logs expired, and what did it load?"""
    now = now or dt.datetime.now(dt.UTC)
    expires = dt.datetime.fromisoformat(record["evidence_logs"]["expires_at"])
    logs = "expired" if now > expires else "available"
    return {
        "schema": record["schema"],
        "candidate": record["candidate"],
        "run": record["run"]["url"],
        "evidence_logs": logs,
        "full_load": sorted(c["cell"] for c in record["cells"] if c["evidence"] == "full-load"),
        "not_full_load": {
            c["cell"]: c["evidence"] for c in record["cells"] if c["evidence"] != "full-load"
        },
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="real-harness release-proof record (#5752)")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("build", help="write release-proof.json from downloaded evidence")
    make.add_argument("evidence", type=Path, nargs="+")
    make.add_argument("--expected", type=Path, default=Path(__file__).with_name("expected.json"))
    make.add_argument("--harness", action="append", required=True)
    make.add_argument("--candidate", required=True, help="main or a vX.Y.Z release tag")
    make.add_argument("--candidate-asset")
    make.add_argument("--candidate-sha256")
    make.add_argument("--lane2", type=Path)
    make.add_argument("--lane3", type=Path)
    make.add_argument("--out", type=Path, required=True)
    show = sub.add_parser("status", help="read a kept release-proof.json")
    show.add_argument("record", type=Path)
    args = parser.parse_args(argv)
    if args.command == "status":
        record = json.loads(args.record.read_text(encoding="utf-8"))
        print(json.dumps(status(record), indent=2))
        return 0
    expected = json.loads(args.expected.read_text(encoding="utf-8"))["cells"]
    candidate = {
        "selector": args.candidate,
        "asset": args.candidate_asset,
        "sha256": args.candidate_sha256,
        "source": (
            f"https://github.com/microsoft/apm/releases/tag/{args.candidate}"
            if args.candidate != "main"
            else f"built from {os.environ.get('GITHUB_SHA', 'this checkout')}"
        ),
    }
    record = build(
        args.evidence,
        expected,
        candidate=candidate,
        harnesses=sorted(set(args.harness)),
        lanes={"lane2": args.lane2, "lane3": args.lane3},
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"[i] release-proof: {record['counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
