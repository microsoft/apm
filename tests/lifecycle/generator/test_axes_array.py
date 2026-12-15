"""The AX covering array: deterministic, fully covering, separate from build_space."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tests.lifecycle.generator import axes, axes_summary
from tests.lifecycle.generator.axes_exec import Expected, merge
from tests.lifecycle.generator.factors import AXES_FACTORS, FACTORS, ORDER, hook_targets
from tests.utils.durable_tree import durable_tree

pytestmark = [
    pytest.mark.unit,
    pytest.mark.lifecycle_smoke,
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
        {"exit": None, "verdict": "refused", "ruling": "P-INV-I7"},
        {"verdict": "two", "alt": (Expected("resolve", 1, "refused", ruling="P-INV-I7"),)},
    ],
)
def test_a_failing_expectation_needs_a_ruling(fields) -> None:
    with pytest.raises(ValueError):
        Expected(**fields)


def test_the_earliest_failing_phase_wins() -> None:
    late = Expected("lock-write", 1, "lock refused", ruling="P-INV-I7")
    early = Expected("resolve", 1, "server error", ruling="P-INV-I7")
    assert merge([late, Expected(), early]) is early
    assert merge([Expected(), Expected()]) == Expected()


def test_a_user_scope_claude_compile_is_reachable() -> None:
    claude = next(t for t in hook_targets() if axes.KNOWN_TARGETS[t].compile_family == "claude")
    cell = {"OP": "compile", "TGT": claude}
    assert axes.violated({**cell, "SCOPE": "project"}) is not None
    assert axes.violated({**cell, "SCOPE": "user"}) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFOs only")
def test_the_durable_tree_sees_a_fifo_removed_or_replaced(tmp_path: Path) -> None:
    fifo = tmp_path / "obstruction"
    os.mkfifo(fifo)
    with_fifo = durable_tree(tmp_path)
    assert with_fifo == {"obstruction": b"special:fifo"}
    fifo.unlink()
    assert durable_tree(tmp_path) != with_fifo
    fifo.write_bytes(b"")
    assert durable_tree(tmp_path) != with_fifo
    fifo.write_bytes(b"special:fifo")
    assert durable_tree(tmp_path) != with_fifo


def test_an_alternative_never_lifts_another_worlds_failure() -> None:
    early = Expected("resolve", 1, "refused", ruling="P-INV-I7", alt=(Expected(ruling="P-INV-I2"),))
    late = Expected(
        "integrate", 1, "refused", ruling="P-LAW-transaction.failed_command_preserves_state"
    )
    merged = merge([early, late])
    outcomes = {(option.fails_at, option.exit) for option in (merged, *merged.alt)}
    assert outcomes == {("resolve", 1), ("integrate", 1)}


def test_a_narrowed_rerun_is_not_reported_as_a_lost_shard(tmp_path: Path) -> None:
    row = axes.rows()[0]
    (tmp_path / "selected-0-of-1.json").write_text(
        json.dumps({"shard": "0/1", "narrowed": True, "ids": [row.id]})
    )
    record = {"id": row.id, "cell": dict(row.cell), "status": "PASS", "asserted": ["x"]}
    record |= {"problems": [], "reason": None, "seconds": 1.0, "command": []}
    selection = axes_summary.load_selection(tmp_path)
    assert "NOT a pass" not in axes_summary.render([record], 1, selection)
    assert "NOT a pass" in axes_summary.render([], 1, selection)
