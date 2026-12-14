"""release_scorecard (#6276): B, F, K and R from a fixture CHANGELOG, fake tag ancestry and issues."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "release_scorecard.py"


def _module():
    spec = importlib.util.spec_from_file_location("release_scorecard", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_SCRIPT = _module()
last_working_release = _SCRIPT.last_working_release
parse_changelog = _SCRIPT.parse_changelog
regression_candidates = _SCRIPT.regression_candidates
regressions_confirmed = _SCRIPT.regressions_confirmed
releases_between = _SCRIPT.releases_between
rollbacks = _SCRIPT.rollbacks
scorecard = _SCRIPT.scorecard

CHANGELOG = """# Changelog

## [Unreleased]

### Fixed

- Not released yet. (#9)

## [0.2.1] - 2026-01-03

### Changed

- Install keeps the old skill set, as before. (#7)

### Fixed

- A fix. (#6)

## [0.2.0] - 2026-01-02

### Breaking changes and upgrade notes

- A removal. (#5)
  - A nested detail that is not its own bullet.

### Added

- A feature in a minor. (#4)

## [0.1.1] - 2026-01-01

### Upgrade notes

- A patch note. (#3)
- Another patch note. (#2)

## [0.1.0] - 2025-12-31

### Fixed

- Out of the window. (#1)
"""

WINDOW = ["0.1.1", "0.2.0", "0.2.1"]
DATES = [
    ("0.1.1", "2026-01-01T00:00:00Z"),
    ("0.2.0", "2026-01-02T00:00:00Z"),
    ("0.2.1", "2026-01-03T00:00:00Z"),
]


def test_breaking_and_non_fix_bullets_per_release() -> None:
    releases = releases_between(parse_changelog(CHANGELOG), "v0.1.1", "v0.2.1")
    rows = {r.version: r for r in releases}

    assert [r.version for r in releases] == WINDOW
    breaking = {"breaking changes and upgrade notes", "upgrade notes"}
    assert [len(rows[v].count(breaking)) for v in WINDOW] == [2, 1, 0]
    lines = CHANGELOG.splitlines()
    assert [lines[n - 1] for n, _ in rows["0.1.1"].count(breaking)] == [
        "- A patch note. (#3)",
        "- Another patch note. (#2)",
    ]
    assert rows["0.2.1"].is_patch and not rows["0.2.0"].is_patch
    assert len(rows["0.2.1"].count({"added", "changed", "deprecated"})) == 1


def test_only_a_next_patch_revert_of_a_shipped_change_is_a_rollback() -> None:
    shipped = {"10": "0.2.0", "11": "0.2.1", "12": "0.2.0", "13": "0.2.0", "14": "0.2.1"}
    shipped |= {"15": "0.2.0", "16": "0.1.1", "17": "0.2.1", "18": "0.2.1"}
    prs = [
        {"number": 11, "title": "revert: #10 (no measured gain)"},
        {"number": 13, "title": "Revert #12 before the tag"},
        {"number": 15, "title": "revert: #16 in the next minor"},
        {"number": 17, "title": "Revert #18 inside the same patch"},
        {"number": 14, "title": "fix(install): keep the skills set, as in 0.1.1"},
    ]

    found = rollbacks(WINDOW, prs, shipped.get)

    assert [(k.release, k.reverted, k.by) for k in found] == [
        ("0.2.0", "#10", "#11"),
        ("0.2.0", "behaviour of 0.2.0", "#14"),
    ]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (" - Last working release (if this used to work): 0.39.2", "0.39.2"),
        ("* last working release (IF THIS USED TO WORK): v0.40.1 on macOS", "0.40.1"),
        (" - Last working release (if this used to work): [e.g. 0.39.2]", None),
        (" - Last working release (if this used to work):", None),
        (" - Last working release (if this used to work): not sure", None),
        (" - APM Version: 0.40.2", None),
    ],
    ids=["filled", "v-prefix-and-case", "placeholder", "empty", "no-version", "absent"],
)
def test_the_last_working_release_line(line: str, expected: str | None) -> None:
    body = f"**Environment**\n - APM Version: 0.40.2\n{line}\n"
    assert last_working_release(body) == expected


def _issue(number: int, created: str, body: str, title: str = "[BUG] x", labels=("type/bug",)):
    return {
        "number": number,
        "title": title,
        "createdAt": created,
        "body": body,
        "labels": [{"name": name} for name in labels],
    }


def test_regression_candidates_come_from_the_field_unless_text_match_is_asked() -> None:
    field = " - Last working release (if this used to work): 0.2.0"
    issues = [
        _issue(1, "2026-01-03T05:00:00Z", field),
        _issue(2, "2026-01-02T05:00:00Z", "This regressed after upgrading."),
        _issue(3, "2026-01-02T06:00:00Z", "Add a regression test for it; not a regression."),
        _issue(4, "2026-01-03T07:00:00Z", field, labels=("type/feature",)),
        _issue(5, "2026-01-03T08:00:00Z", field, title="[FLAKE] slow shard"),
        _issue(6, "2025-12-30T00:00:00Z", field),
        _issue(7, "2026-01-02T00:00:00Z", field),
        _issue(8, "2026-01-03T09:00:00Z", field, labels=("type/bug", "regression")),
    ]

    by_field = regression_candidates(issues, DATES)
    by_text = regression_candidates(issues, DATES, text_match=True)

    assert [(r["release"], r["number"], r["last_working"]) for r in by_field] == [
        ("0.2.1", 1, "0.2.0"),
        ("0.2.0", 7, "0.2.0"),
    ]
    assert [(r["release"], r["number"]) for r in by_text] == [
        ("0.2.1", 1),
        ("0.2.0", 2),
        ("0.2.0", 7),
    ]


def test_the_scorecard_computes_criteria_2_and_6_and_links_the_rest() -> None:
    row = {
        "B": 0,
        "F": 1,
        "K": 1,
        "R": [8],
        "R_candidates": [1, 7],
        "evidence_2": "CHANGELOG.md:14",
        "evidence_6": "#14 reverts behaviour of 0.2.0",
    }

    table = scorecard("0.2.1", row, "microsoft/apm")

    assert (
        "| 2 | No breaking or upgrade-note entry, and no feature, in a patch release | not met | CHANGELOG.md:14 |"
        in table
    )
    assert (
        "| 6 | No frozen-surface change needed a rollback in the next patch | not met | #14 reverts behaviour of 0.2.0 |"
        in table
    )
    assert table.count("not yet measurable") == 7
    assert (
        "Regressions (confirmed, label `regression`): 1\n- #8: https://github.com/microsoft/apm/issues/8\n"
        in table
    )
    assert (
        "Regression candidates (not counted until triage confirms and labels them): #1 #7" in table
    )
    assert table.isascii()


def test_criterion_6_waits_for_the_next_patch() -> None:
    row = {
        "B": 0,
        "F": 0,
        "K": 0,
        "K_final": False,
        "R": [],
        "R_candidates": [],
        "evidence_2": "CHANGELOG.md",
        "evidence_6": "none",
    }

    pending = scorecard("0.2.1", row, "microsoft/apm")
    final = scorecard("0.2.1", row | {"K_final": True}, "microsoft/apm")

    assert (
        "| 6 | No frozen-surface change needed a rollback in the next patch | pending | next patch not released yet |"
        in pending
    )
    assert (
        "| 6 | No frozen-surface change needed a rollback in the next patch | met | none |" in final
    )
    assert (
        "| 2 | No breaking or upgrade-note entry, and no feature, in a patch release | met | CHANGELOG.md |"
        in final
    )
    assert "Regressions (confirmed, label `regression`): 0\nRegression candidates" in final


def test_a_confirmed_regression_lands_on_the_release_after_its_last_working_one() -> None:
    def field(version: str) -> str:
        return f" - Last working release (if this used to work): {version}"

    issues = [
        _issue(1, "2026-01-03T05:00:00Z", field("0.1.1"), labels=("regression",)),
        _issue(2, "2026-01-02T05:00:00Z", "no field, confirmed", labels=("type/bug", "regression")),
        _issue(3, "2026-01-03T06:00:00Z", field("0.2.1"), labels=("regression",)),
        _issue(4, "2026-01-03T07:00:00Z", field("0.1.1")),
    ]

    found = regressions_confirmed(issues, DATES)

    assert [(r["release"], r["number"]) for r in found] == [
        ("0.2.0", 1),
        ("0.2.0", 2),
        ("0.2.1", 3),
    ]
