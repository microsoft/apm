"""The #5838 install floor table is judged, not just written: each rule has a cell."""

from __future__ import annotations

import copy
import json

import pytest

from tests.fixtures.perf.count_budgets import (
    FLOOR_COUNTERS,
    FLOOR_TABLE_PATH,
    floor_table_problems,
    install_phase_buckets,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


@pytest.fixture
def table() -> dict:
    return json.loads(FLOOR_TABLE_PATH.read_text(encoding="utf-8"))


def _observed(table: dict) -> dict[str, dict[str, int]]:
    """The table's own measured counts, all put on each row's first bucket."""
    return {
        row["buckets"][0]: {c: row["counters"][c]["measured"] for c in FLOOR_COUNTERS}
        for row in table["rows"]
    }


def test_the_committed_table_holds_for_its_measured_counts(table: dict) -> None:
    assert floor_table_problems(table, _observed(table), install_phase_buckets()) == []


def test_a_row_above_its_floor_without_a_faster_design_is_refused(table: dict) -> None:
    row = next(r for r in table["rows"] if r["phase"] == "integrate")
    row["design"] = ""
    problems = floor_table_problems(table, _observed(table), install_phase_buckets())
    assert any(p.startswith("integrate: above its floor") and "no design" in p for p in problems)


def test_a_row_without_a_cost_line_is_refused(table: dict) -> None:
    table["rows"][0]["cost"] = "17.9%"
    problems = floor_table_problems(table, _observed(table), install_phase_buckets())
    assert f"{table['rows'][0]['phase']}: no cost: line" in problems


def test_a_count_over_its_phase_budget_is_refused(table: dict) -> None:
    observed = _observed(table)
    budget = table["rows"][3]["counters"]["stat_calls"]["budget"]
    observed[table["rows"][3]["buckets"][0]]["stat_calls"] = budget + 1
    problems = floor_table_problems(table, observed, install_phase_buckets())
    assert any("stat_calls: observed" in p for p in problems)


def test_a_new_install_phase_needs_a_row() -> None:
    table = json.loads(FLOOR_TABLE_PATH.read_text(encoding="utf-8"))
    source = '_run_phase("resolve", a, c)\n_run_phase("brand_new", b, c)\n'
    buckets = install_phase_buckets(source) | install_phase_buckets()
    problems = floor_table_problems(table, _observed(table), buckets)
    assert "install phase bucket 'brand_new' has no floor-table row" in problems
    assert "install phase bucket 'after brand_new' has no floor-table row" in problems


def test_a_phase_in_two_rows_is_refused(table: dict) -> None:
    doubled = copy.deepcopy(table)
    doubled["rows"][1]["buckets"].append("pre")
    problems = floor_table_problems(doubled, _observed(table), install_phase_buckets())
    assert any(p.startswith("bucket 'pre' is in two rows") for p in problems)


def test_every_record_phase_needs_its_own_row(table: dict) -> None:
    merged = copy.deepcopy(table)
    first, second = merged["rows"][0], merged["rows"].pop(1)
    first["buckets"] += second["buckets"]
    problems = floor_table_problems(merged, _observed(table), install_phase_buckets())
    assert "record phase 'CLI validation and manifest' has no floor-table row" in problems
