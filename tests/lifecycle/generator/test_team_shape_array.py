"""The TS (team-shape) covering array: deterministic, fully covering, cited to the code."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.generator import team_shape as ts

pytestmark = [
    pytest.mark.unit,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I7"),
]

_REPO = Path(__file__).resolve().parents[3]


def test_every_requirement_is_covered_or_excluded_by_a_named_constraint() -> None:
    array = ts.build()
    assert ts.verify_coverage(array) == []
    for kind, total in array.total.items():
        assert array.covered[kind] + sum(array.excluded.get(kind, {}).values()) == total


def test_team_shape_is_crossed_with_every_listed_op() -> None:
    pairs = {(row.cell["TEAM"], row.cell["OP"]) for row in ts.rows()}
    assert pairs == {(team, op) for team in ts.TEAM_SHAPES for op in ts.TS_OPS}


def test_every_row_is_a_full_admissible_assignment() -> None:
    for row in ts.rows():
        assert tuple(row.cell) == ts.TS_ORDER
        assert ts.violated(row.cell) is None, row.key
        assert row.id == ts.row_id(row.cell)


def test_the_array_is_deterministic() -> None:
    first = ts.build()
    ts.build.cache_clear()
    assert ts.build().digest == first.digest


@pytest.mark.parametrize(
    "cell",
    [
        # A removal of a member whose lockfile commit fails (success lines vs commit).
        {"TEAM": "explicit", "OP": "targets-remove", "NAMED": "member", "FAULT": "lock-write"},
        # A no-op removal from a null legacy declaration (never rewritten).
        {"TEAM": "legacy-null", "OP": "targets-remove", "NAMED": "outsider", "FAULT": "none"},
    ],
    ids=["failed-member-removal", "noop-legacy-null-removal"],
)
def test_the_split_authority_triples_force_the_escaped_cells(cell) -> None:
    assert any(dict(row.cell) == cell for row in ts.rows()), cell


@pytest.mark.parametrize("value", sorted(ts.BRANCHES), ids=lambda v: "=".join(v))
def test_each_partition_cites_a_branch_present_in_the_source(value) -> None:
    for branch in ts.BRANCHES[value]:
        text = (_REPO / branch.path).read_text(encoding="utf-8")
        assert branch.text in text, f"{value}: {branch.path} no longer holds {branch.text!r}"


def test_every_partitioned_value_cites_a_branch() -> None:
    cited = set(ts.BRANCHES)
    for name in ("TEAM", "NAMED", "FAULT"):
        for value in ts.TS_FACTORS[name]:
            assert value == "none" or (name, value) in cited, (name, value)


def test_the_harnesses_come_from_the_capability_table() -> None:
    member, outsider = ts.team_harnesses()
    assert member != outsider
    assert {member, outsider} <= set(KNOWN_TARGETS)
