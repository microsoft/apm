"""The AX covering array: deterministic, fully covering, separate from build_space."""

from __future__ import annotations

import pytest

from tests.lifecycle.generator import axes
from tests.lifecycle.generator.axes_exec import Expected, merge
from tests.lifecycle.generator.factors import AXES_FACTORS, FACTORS, ORDER, hook_targets

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_every_requirement_is_covered_or_excluded_by_a_named_constraint() -> None:
    array = axes.build()
    assert axes.verify_coverage(array) == []
    for kind, total in array.total.items():
        assert array.covered[kind] + sum(array.excluded.get(kind, {}).values()) == total


def test_every_row_is_a_full_admissible_assignment() -> None:
    for row in axes.rows():
        assert tuple(row.cell) == axes.AXES_ORDER
        assert axes.violated(row.cell) is None, row.key
        assert row.id == axes.row_id(row.cell)


def test_the_array_is_deterministic() -> None:
    first = axes.build()
    axes.build.cache_clear()
    assert axes.build().digest == first.digest


def test_tgt_is_derived_from_the_capability_table() -> None:
    assert AXES_FACTORS["TGT"] == hook_targets()
    assert hook_targets()


def test_the_family_leaves_the_obligation_space_factors_untouched() -> None:
    assert "home-root" not in FACTORS["SCOPE"]
    assert not {"HOST", "RESP", "FTYPE", "PROV", "PHASE", "REFMOVE", "ENV"} & set(ORDER)


def test_shards_partition_the_rows() -> None:
    parts = [axes.shard(index, 7) for index in range(7)]
    assert [row for part in parts for row in part] == list(axes.rows())


@pytest.mark.parametrize(
    "fields",
    [
        {"fails_at": "resolve", "exit": 1, "verdict": "refused"},
        {"exit": None, "verdict": "law"},
        {"exit": None, "verdict": "refused", "ruling": "R81"},
        {"verdict": "two", "alt": (Expected("resolve", 1, "refused", ruling="R81"),)},
        {"fails_at": "integrate", "exit": 1, "verdict": "kept", "ruling": "R93", "partial": True},
    ],
)
def test_a_failing_expectation_needs_a_ruling(fields) -> None:
    with pytest.raises(ValueError):
        Expected(**fields)


def test_the_earliest_failing_phase_wins() -> None:
    late = Expected("lock-write", 1, "lock refused", ruling="R81")
    early = Expected("resolve", 1, "rate limited", ruling="R81")
    assert merge([late, Expected(), early]) is early
    assert merge([Expected(), Expected()]) == Expected()
