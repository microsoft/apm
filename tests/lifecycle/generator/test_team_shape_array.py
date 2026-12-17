"""The TS (team-shape) covering array: deterministic, fully covering, cited to the code."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.generator import team_shape as ts
from tests.lifecycle.generator import team_shape_exec as laws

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
        # An empty team installed under compilation.target.enforce (#6968).
        {"TEAM": "empty", "OP": "install", "POLICY": "enforce"},
        # allow judged under enforce (#6968, policy_checks._check_compilation_target).
        {"TEAM": "explicit", "OP": "install", "POLICY": "enforce-and-allow"},
    ],
    ids=[
        "failed-member-removal",
        "noop-legacy-null-removal",
        "empty-team-under-enforce",
        "allow-under-enforce",
    ],
)
def test_the_split_authority_triples_force_the_escaped_cells(cell) -> None:
    assert any(cell.items() <= row.cell.items() for row in ts.rows()), cell


@pytest.mark.parametrize("value", sorted(ts.BRANCHES), ids=lambda v: "=".join(v))
def test_each_partition_cites_a_branch_present_in_the_source(value) -> None:
    for branch in ts.BRANCHES[value]:
        text = (_REPO / branch.path).read_text(encoding="utf-8")
        assert branch.text in text, f"{value}: {branch.path} no longer holds {branch.text!r}"


def test_every_partitioned_value_cites_a_branch() -> None:
    cited = set(ts.BRANCHES)
    for name in ("TEAM", "NAMED", "FAULT", "POLICY"):
        for value in ts.TS_FACTORS[name]:
            assert value == "none" or (name, value) in cited, (name, value)


def test_the_harnesses_come_from_the_capability_table() -> None:
    member, outsider = ts.team_harnesses()
    assert member != outsider
    assert {member, outsider} <= set(KNOWN_TARGETS)


def _row(**cell: str) -> ts.TsRow:
    full = {"TEAM": "explicit", "OP": "install", "NAMED": "none", "FAULT": "none"}
    full |= {"POLICY": "none", **cell}
    return ts.TsRow(ts.row_id(full), full)


def test_a_planted_removal_claim_about_a_file_still_on_disk_is_red(tmp_path: Path) -> None:
    root = sorted(laws.harness_output_roots())[0]
    (tmp_path / root / "skills" / "lint").mkdir(parents=True)
    output = f"Removed {root}/skills/lint/: no team harness uses it now\n"
    assert laws.claims_hold(output, tmp_path, b"a", b"a") == [
        f"printed 'Removed {root}/skills/lint/' but {root}/skills/lint is still on disk"
    ]
    (tmp_path / root / "skills" / "lint").rmdir()
    assert laws.claims_hold(output, tmp_path, b"a", b"a") == []
    assert laws.claims_hold("apm.yml unchanged for it\n", tmp_path, b"a", b"b") == [
        "printed 'apm.yml unchanged' but apm.yml changed"
    ]
    assert laws.claims_hold("[*] Uninstall complete\n", tmp_path, b"a", b"a", 1) == [
        "exit 1 but printed '[*] Uninstall complete'"
    ]


def test_a_planted_noop_rewrite_of_the_declaration_is_red() -> None:
    row = _row(TEAM="legacy-null", OP="targets-remove", NAMED="outsider")
    before = "name: t\ntarget: null\n"
    problems = laws.declaration_kept(row, before, "name: t\ntargets: []\n")
    assert problems == [
        f"a no-op targets remove {ts.team_harnesses()[1]} rewrote apm.yml: "
        "{'target': None} -> {'targets': []}"
    ]
    assert laws.declaration_kept(row, before, before) == []
    install = _row(OP="install")
    assert laws.declaration_kept(install, "targets: [a]\n", "targets: [b]\n") == [
        "install rewrote the declaration {'targets': ['a']} -> {'targets': ['b']}"
    ]


def test_a_planted_enforce_pass_on_a_declared_empty_team_is_red() -> None:
    row = _row(TEAM="empty", POLICY="enforce")
    assert laws.policy_ruling(row, 0) == ["POLICY=enforce with TEAM=empty exited 0, not refused"]
    assert laws.policy_ruling(row, 1) == []
    assert laws.policy_ruling(_row(TEAM="omitted", POLICY="enforce"), 1) == [
        "POLICY=enforce with TEAM=omitted exited 1"
    ]
    both = _row(POLICY="enforce-and-allow")
    assert laws.policy_ruling(both, 0) == [
        "POLICY=enforce-and-allow with TEAM=explicit exited 0, not refused"
    ]
    assert laws.policy_ruling(_row(POLICY="enforce-and-allow", FAULT="lock-write"), 0) == []
