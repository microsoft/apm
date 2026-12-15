"""The #6279 release check's pure rules: the rerun preflight and the scorecard row."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_SPEC = importlib.util.spec_from_file_location(
    "release_budget_asset_rules",
    Path(__file__).resolve().parents[2] / "scripts" / "perf" / "release_budget_asset.py",
)
release_budget_asset = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = release_budget_asset
_SPEC.loader.exec_module(release_budget_asset)


def _attempt1(rerun: dict[str, bool], run_id: str = "41") -> dict:
    return {
        "schema": release_budget_asset.SCHEMA,
        "tag": "v0.42.0",
        "previous": "0.41.0",
        "attempt": 1,
        "run_id": run_id,
        "populations": {
            name: {
                "exit": 3 if again else 0,
                "instrument": {"verdict": "VALID"},
                "release": {},
                "budget": {"attempt": 1, "rerun": again, "cells": []},
            }
            for name, again in rerun.items()
        }
        | {
            name: release_budget_asset._missing()
            for name in release_budget_asset.REQUIRED_POPULATIONS
            if name not in rerun
        },
    }


_ATTEMPT1 = {"perf-budget-v0.42.0.json", "perf-budget-v0.42.0.md"}


_RERUN = {"perf-budget-v0.42.0-rerun.json", "perf-budget-v0.42.0-rerun.md"}


def test_preflight_accepts_the_one_rerun_and_keeps_the_attempt1_baseline() -> None:
    previous = release_budget_asset.preflight(
        "v0.42.0", 2, _ATTEMPT1, "", "41", _attempt1({"linux-pypi": True})
    )

    assert previous == "0.41.0"


@pytest.mark.parametrize(
    ("attempt", "assets", "previous", "prior", "document", "message"),
    [
        (2, _ATTEMPT1 | _RERUN, "", "41", {"linux-pypi": True}, "attempt 2 is final"),
        (1, _ATTEMPT1, "0.41.0", "", None, "attempt 1 is final"),
        (2, set(), "", "41", {"linux-pypi": True}, "no published attempt-1"),
        (2, _ATTEMPT1, "", "99", {"linux-pypi": True}, "not the run that published"),
        (2, _ATTEMPT1, "0.40.3", "41", {"linux-pypi": True}, "baseline"),
        (2, _ATTEMPT1, "", "41", {"linux-pypi": False}, "a rerun is refused"),
    ],
    ids=[
        "second-rerun",
        "republish-attempt-1",
        "no-attempt-1",
        "other-run",
        "other-baseline",
        "nothing-inconclusive",
    ],
)
def test_preflight_refuses_before_any_benchmark(
    attempt, assets, previous, prior, document, message
) -> None:
    attempt1 = _attempt1(document) if document is not None else None

    with pytest.raises(release_budget_asset.AssetError, match=message):
        release_budget_asset.preflight("v0.42.0", attempt, assets, previous, prior, attempt1)


def _document(tag: str = "v0.42.0", attempt: int = 1, p50: float = 1.01) -> dict:
    cell = {"cell": "tree-10/install-cold/30", "t": 0.03, "p50": p50, "verdict": "PASS"}
    reported = {"cell": "tree-10/install-noop/30", "t": None, "p50": 1.0, "verdict": "REPORTED"}
    population = {"exit": 0, "instrument": {}, "release": {}, "budget": {"cells": [cell, reported]}}
    return {
        "schema": release_budget_asset.SCHEMA,
        "tag": tag,
        "previous": "0.41.0",
        "attempt": attempt,
        "run_id": "77",
        "populations": {"linux-pypi": population},
    }


_RUN = "https://github.com/microsoft/apm/actions/runs/77"


def test_the_scorecard_upserts_one_row_per_release_and_attempt() -> None:
    first = release_budget_asset.scorecard("", _document(), _RUN)
    again = release_budget_asset.scorecard(first, _document(p50=1.02), _RUN)
    both = release_budget_asset.scorecard(again, _document("v0.43.0"), _RUN)
    rerun = release_budget_asset.scorecard(both, _document("v0.43.0", 2), _RUN)
    rows = [line for line in rerun.splitlines() if line.startswith("| v")]

    assert first.startswith(release_budget_asset.SCORECARD_MARKER)
    assert again.count("| v0.42.0 vs 0.41.0 |") == 1 and "1.020" in again and "1.010" not in again
    assert [r.split(" | ")[0:2] for r in rows] == [
        ["| v0.43.0 vs 0.41.0", "1"],
        ["| v0.43.0 vs 0.41.0", "2"],
        ["| v0.42.0 vs 0.41.0", "1"],
    ]
    assert "linux-pypi PASS" in rows[2] and "install-cold 1.010 (T 3%) PASS" in first
    assert "install-noop" not in rows[2]


def test_the_scorecard_ignores_a_body_it_does_not_own() -> None:
    body = release_budget_asset.scorecard("| v9.9.9 vs 9.9.8 | 1 | forged |", _document(), _RUN)

    assert "v9.9.9" not in body


def test_scorecard_cell_text_cannot_break_the_table_or_inject_markdown() -> None:
    document = _document()
    cell = document["populations"]["linux-pypi"]["budget"]["cells"][0]
    cell["verdict"] = "PASS | x | [y](https://evil.example) <img>\n| v9.9.9 vs 9.9.8 | 1 |"

    body = release_budget_asset.scorecard("", document, _RUN)
    row = next(line for line in body.splitlines() if line.startswith("| v0.42.0"))

    assert row.count(" | ") == 4
    assert "PASS \\| x \\| \\[y\\](https://evil.example) &lt;img&gt;" in row
    assert "v9.9.9" not in [line[:8] for line in body.splitlines()]
