"""The upgrade lane's reviewed deltas only grow with a review (#5515 O17, #6277 lane 2).

``tests/lifecycle/upgrade/allowed_deltas.yaml`` decides which differences
between a previous release's state and the candidate's are accepted, so a row
the base did not have must cite the issue or pull request that reviewed it.
"""

from __future__ import annotations

import re

import pytest
import yaml

from tests.lifecycle import harness_ratchet
from tests.lifecycle.upgrade import oracles, producers

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

_REVIEW = re.compile(r"^#\d+$")
_LOCK_FIELD = re.compile(r"^((dependencies|deployments)\[\]\.)?[A-Za-z_][A-Za-z0-9_-]*$")


def _rows(text: str) -> list[dict]:
    return list((yaml.safe_load(text) or {}).get("deltas") or [])


def row_problems(rows: list[dict]) -> list[str]:
    problems = []
    for index, row in enumerate(rows):
        where = f"deltas[{index}]"
        if bool(row.get("field")) == bool(row.get("path")):
            problems.append(f"{where}: name exactly one of field or path")
        if not row.get("reason") or not row.get("release"):
            problems.append(f"{where}: needs a reason and the release that introduced it")
        if not _REVIEW.match(str(row.get("review", ""))):
            problems.append(f"{where}: review must cite '#<issue or PR>'")
        if row.get("field") and not _LOCK_FIELD.match(row["field"]):
            problems.append(f"{where}: field {row['field']!r} is not in audit naming")
        if row.get("additive_lock_field") and not row.get("field"):
            problems.append(f"{where}: only a lock field can be additive")
    return problems


def _key(row: dict) -> tuple:
    return (row.get("field"), row.get("path"), bool(row.get("additive_lock_field")))


def growth(head: list[dict], base: list[dict]) -> list[dict]:
    """Rows at head the base lacks, a widened row included."""
    known = {_key(row) for row in base}
    return [row for row in head if _key(row) not in known]


def growth_problems(new: list[dict], candidate: str) -> list[str]:
    """A new row is reviewed and belongs to the release being made, never backdated."""
    problems = row_problems(new)
    problems += [
        f"{row.get('field') or row.get('path')}: a new delta is introduced by {candidate}, "
        f"not {row.get('release')}"
        for row in new
        if str(row.get("release")) != candidate
    ]
    return problems


def test_every_reviewed_delta_is_well_formed() -> None:
    assert row_problems(_rows(oracles.ALLOWLIST_PATH.read_text(encoding="utf-8"))) == []
    assert oracles.load_allowlist() == oracles.ALLOWLIST


def test_a_row_without_a_review_or_in_another_naming_is_refused() -> None:
    bad = [{"field": "skill paths", "reason": "r", "release": "0.40.2", "review": "5990"}]
    assert row_problems(bad) == [
        "deltas[0]: review must cite '#<issue or PR>'",
        "deltas[0]: field 'skill paths' is not in audit naming",
    ]


def test_the_allowlist_grows_only_with_reviewed_rows() -> None:
    commit = harness_ratchet.resolve_base_commit()
    if commit is None:
        pytest.skip("outside CI and origin/main is not available")
    rel = oracles.ALLOWLIST_PATH.relative_to(harness_ratchet.ROOT).as_posix()
    shown = harness_ratchet._git(harness_ratchet.ROOT, "show", f"{commit}:{rel}")
    base = _rows(shown.stdout) if shown.returncode == 0 else []
    head = _rows(oracles.ALLOWLIST_PATH.read_text(encoding="utf-8"))
    problems = growth_problems(growth(head, base), producers.candidate_version())
    assert not problems, f"allowlist grew without review: {problems}"


def test_widening_an_existing_row_to_additive_counts_as_growth() -> None:
    base = [{"field": "dependencies[].x", "additive_lock_field": False}]
    head = [{"field": "dependencies[].x", "additive_lock_field": True}]
    assert growth(head, base) == head
    assert growth_problems(head, "0.41.0") == [
        "deltas[0]: needs a reason and the release that introduced it",
        "deltas[0]: review must cite '#<issue or PR>'",
        "dependencies[].x: a new delta is introduced by 0.41.0, not None",
    ]
