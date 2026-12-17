"""release_scorecard (#6276): B, F, K and R from a fixture CHANGELOG, fake tag ancestry and issues."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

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
main = _SCRIPT.main
parse_changelog = _SCRIPT.parse_changelog
regression_candidates = _SCRIPT.regression_candidates
regressions_confirmed = _SCRIPT.regressions_confirmed
releases_between = _SCRIPT.releases_between
reported_on_prerelease = _SCRIPT.reported_on_prerelease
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
        (
            " - Last working release (if this used to work):\n"
            " - VSCode Version (if relevant): 1.80.0",
            None,
        ),
    ],
    ids=[
        "filled",
        "v-prefix-and-case",
        "placeholder",
        "empty",
        "no-version",
        "absent",
        "empty-then-next-line",
    ],
)
def test_the_last_working_release_line(line: str, expected: str | None) -> None:
    body = f"**Environment**\n - APM Version: 0.40.2\n{line}\n"
    assert last_working_release(body) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.3.0-rc.1", True),
        ("0.41.0rc1", True),
        ("v0.41.0rc1", True),
        ("v0.41.0-rc.1", True),
        ("0.41.0b2", True),
        ("0.41.0a1", True),
        ("1.0.0-beta.2", True),
        ("0.40.3 binary", False),
        ("0.40.3 as installed", False),
        ("0.40.3 (brew)", False),
        ("[e.g. 0.1.0-rc.1]", False),
    ],
    ids=[
        "semver-rc",
        "pep440-rc",
        "v-pep440-rc",
        "v-semver-rc",
        "pep440-b",
        "pep440-a",
        "semver-beta",
        "prose-binary",
        "prose-as-installed",
        "release-with-note",
        "placeholder",
    ],
)
def test_only_a_prerelease_version_marks_a_report_as_prerelease(
    version: str, expected: bool
) -> None:
    assert reported_on_prerelease(f"**Environment**\n - APM Version: {version}\n") is expected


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
        _issue(9, "2026-01-03T10:00:00Z", f" - APM Version: 0.3.0-rc.1\n{field}"),
        _issue(10, "2026-01-03T11:00:00Z", f" - APM Version: [e.g. 0.1.0]\n{field}"),
    ]

    by_field = regression_candidates(issues, DATES)
    by_text = regression_candidates(issues, DATES, text_match=True)

    assert [(r["release"], r["number"], r["last_working"]) for r in by_field] == [
        ("0.2.1", 1, "0.2.0"),
        ("0.2.0", 7, "0.2.0"),
        ("0.2.1", 10, "0.2.0"),
    ]
    assert [(r["release"], r["number"]) for r in by_text] == [
        ("0.2.1", 1),
        ("0.2.0", 2),
        ("0.2.0", 7),
        ("0.2.1", 10),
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
    assert table.count("not yet measurable") == 6
    assert "| 7 | No security advisory waits more than 14 days for triage | not measured |" in table
    assert "advisory: 0 days" not in table
    confirmed = table.split("Regressions (confirmed, label `regression`): 1\n- #8: ", 1)[1]
    link = urlparse(confirmed.split("\n", 1)[0])
    assert (link.scheme, link.hostname, link.path) == (
        "https",
        "github.com",
        "/microsoft/apm/issues/8",
    )
    assert (
        "Regression candidates (not counted until triage confirms and labels them): #1 #7" in table
    )
    assert _SCRIPT.CAVEAT in table
    assert table.isascii()


def test_criterion_2_does_not_judge_a_minor_release() -> None:
    row = {
        "type": "minor",
        "B": 2,
        "F": 0,
        "K": 0,
        "R": [],
        "R_candidates": [],
        "evidence_2": "CHANGELOG.md:30",
        "evidence_6": "none",
    }

    table = scorecard("0.2.0", row, "microsoft/apm")

    assert (
        "| 2 | No breaking or upgrade-note entry, and no feature, in a patch release "
        "| not applicable | minor release; criterion 2 covers patch releases |"
    ) in table
    assert "| not met |" not in table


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


def _completed(args: list[str], stdout: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(args, returncode, stdout, "")


@pytest.mark.parametrize(("rows", "capped"), [(999, False), (1000, True)])
def test_a_search_at_the_result_cap_fails_naming_its_span(monkeypatch, rows, capped) -> None:
    payload = json.dumps([{"number": n} for n in range(rows)])
    monkeypatch.setattr(subprocess, "run", lambda args, **_: _completed(args, payload))

    if capped:
        with pytest.raises(SystemExit) as raised:
            _SCRIPT._gh_search("microsoft/apm", "issue", "created", DATES, "number")
        assert "created:2026-01-01..2026-01-02 hit the 1000 cap" in str(raised.value)
    else:
        found = _SCRIPT._gh_search("microsoft/apm", "issue", "created", DATES, "number")
        assert len(found) == rows


TIMELINE_CHANGELOG = """# Changelog

## [0.1.3] - 2026-02-04

### Fixed

- Restore. (#11)

## [0.1.2] - 2026-02-03

### Fixed

- Fix. (#10)

## [0.1.1] - 2026-02-02

### Fixed

- Fix. (#13)

## [0.1.0] - 2026-02-01

### Added

- Feature. (#12)
"""

TAG_DATES = {
    "0.1.0": "2026-02-01T00:00:00Z",
    "0.1.1": "2026-02-02T00:00:00Z",
    "0.1.2": "2026-02-03T00:00:00Z",
    "0.1.3": "2026-02-04T00:00:00Z",
}


def test_an_ancestry_error_fails_instead_of_dropping_the_rollback(monkeypatch) -> None:
    def run(args, **_):
        if args[:3] == ["gh", "pr", "view"]:
            return _completed(args, "sha-missing")
        return _completed(args, returncode=128)

    monkeypatch.setattr(subprocess, "run", run)
    shipped_in = _SCRIPT._shipped_in_git(["0.2.0", "0.2.1"], "microsoft/apm")

    with pytest.raises(SystemExit) as raised:
        shipped_in("14")
    assert "git merge-base --is-ancestor sha-missing v0.2.0 exited 128" in str(raised.value)


@pytest.mark.parametrize("answer", ["", "[e.g. 0.39.2]", "not sure"])
def test_template_wording_alone_is_not_a_text_match_candidate(answer: str) -> None:
    body = f"**Environment**\n - Last working release (if this used to work): {answer}\n"

    assert (
        regression_candidates([_issue(1, "2026-01-03T05:00:00Z", body)], DATES, text_match=True)
        == []
    )


def test_tag_dates_compare_in_utc_with_github_timestamps(monkeypatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda args, **_: _completed(args, "2026-01-03T12:00:00+02:00\n")
    )

    dates = _SCRIPT._tag_dates(["0.2.1"])
    window = [*DATES[:2], *dates]
    found = regression_candidates(
        [
            _issue(
                1, "2026-01-03T11:00:00Z", " - Last working release (if this used to work): 0.2.0"
            )
        ],
        window,
    )

    assert dates == [("0.2.1", "2026-01-03T10:00:00Z")]
    assert [(r["release"], r["number"]) for r in found] == [("0.2.1", 1)]


ADVISORY_NOW = datetime(2026, 12, 16, 23, 0, tzinfo=UTC)
ADVISORIES = [
    {
        "ghsa_id": "GHSA-abcd-efgh-ijkl",
        "summary": "Token leak in lockfile writer",
        "created_at": "2026-12-01T22:00:00Z",
    },
    {
        "ghsa_id": "GHSA-mnop-qrst-uvwx",
        "summary": "Path escape in archive reader",
        "created_at": "2026-12-15T09:00:00Z",
    },
]
FORBIDDEN = (
    'gh: Must have admin rights to Repository. (HTTP 403) {"ghsa_id": "GHSA-abcd-efgh-ijkl"}'
)


def _advisory_api(advisories: list[dict], returncode: int = 0):
    """A fake ``gh api`` for the triage read; it projects only what the script asks for."""

    def run(args, **_):
        assert args[:3] == ["gh", "api", "--paginate"]
        assert args[3] == "repos/microsoft/apm/security-advisories?state=triage&per_page=100"
        assert args[4:] == ["--jq", ".[].created_at"]
        if returncode:
            return subprocess.CompletedProcess(args, returncode, "", FORBIDDEN)
        return _completed(args, "".join(f"{a['created_at']}\n" for a in advisories))

    return run


def _score_row(**extra) -> dict:
    return {
        "B": 0,
        "F": 0,
        "K": 0,
        "R": [],
        "R_candidates": [],
        "evidence_2": "CHANGELOG.md",
        "evidence_6": "none",
    } | extra


@pytest.mark.parametrize(
    ("wait", "status", "days"),
    [
        (timedelta(days=15), "not met", 15),
        (timedelta(days=14, seconds=1), "not met", 14),
        (timedelta(days=14), "met", 14),
        (timedelta(0), "met", 0),
    ],
    ids=["over-14-days", "one-second-over", "at-14-days", "none-in-triage"],
)
def test_criterion_7_reports_the_oldest_untriaged_advisory_age(
    wait: timedelta, status: str, days: int
) -> None:
    row = _score_row(advisory_wait_seconds=wait.total_seconds())
    table = scorecard("0.2.1", row, "microsoft/apm")
    line = f"oldest untriaged repository advisory: {days} days"

    assert (
        f"| 7 | No security advisory waits more than 14 days for triage | {status} | {line} |"
        in table
    )
    assert line in table.splitlines()


@pytest.mark.parametrize(
    ("created", "wait"),
    [
        (ADVISORIES, timedelta(days=15, hours=1)),
        (ADVISORIES[1:], timedelta(days=1, hours=14)),
        ([], timedelta(0)),
    ],
    ids=["oldest-wins", "fresh", "none"],
)
def test_the_triage_read_ages_the_oldest_advisory_unrounded(
    monkeypatch, created: list[dict], wait: timedelta
) -> None:
    monkeypatch.setattr(subprocess, "run", _advisory_api(created))

    assert _SCRIPT.triage_advisory_age("microsoft/apm", ADVISORY_NOW) == wait


@pytest.mark.parametrize(
    "run",
    [
        _advisory_api(ADVISORIES, returncode=1),
        lambda args, **_: _completed(args, "not-a-date\n"),
        lambda args, **_: (_ for _ in ()).throw(FileNotFoundError("gh")),
    ],
    ids=["forbidden", "unparseable", "no-gh"],
)
def test_an_unreadable_triage_read_is_not_measured_never_zero(monkeypatch, capsys, run) -> None:
    monkeypatch.setattr(subprocess, "run", run)

    wait = _SCRIPT.triage_advisory_age("microsoft/apm", ADVISORY_NOW)
    table = scorecard("0.2.1", _score_row(advisory_wait_seconds=wait), "microsoft/apm")
    captured = capsys.readouterr()

    assert wait is None
    assert (
        "| 7 | No security advisory waits more than 14 days for triage | not measured "
        "| the token cannot read repository security advisories |"
    ) in table
    assert "oldest untriaged repository advisory: not measured" in table.splitlines()
    assert "0 days" not in table
    assert captured.out == captured.err == ""
    assert "403" not in table and "GHSA" not in table
