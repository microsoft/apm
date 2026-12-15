"""release_scorecard (#6276): B, F, K and R from a fixture CHANGELOG, fake tag ancestry and issues."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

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
    assert table.count("not yet measurable") == 7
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


def test_offline_never_reports_missing_evidence_as_clean(tmp_path, capsys) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")

    main(["--from", "v0.1.1", "--to", "v0.2.1", "--changelog", str(changelog), "--offline"])
    table = capsys.readouterr().out
    main(
        [
            "--from",
            "v0.1.1",
            "--to",
            "v0.2.1",
            "--changelog",
            str(changelog),
            "--offline",
            "--scorecard",
        ]
    )
    card = capsys.readouterr().out

    assert "0.2.1    patch   0   1 n/a n/a  n/a" in table.splitlines()
    assert _SCRIPT.CAVEAT in table
    assert "Regressions (confirmed, label `regression`): not measured (offline)" in card
    assert "Regression candidates: not measured (offline)" in card
    assert (
        "| 6 | No frozen-surface change needed a rollback in the next patch "
        "| not measured (offline) | rerun without --offline |"
    ) in card
    assert _SCRIPT.CAVEAT in card
    assert ": 0" not in card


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


def test_an_older_to_tag_sees_its_next_patch_and_ignores_older_and_later_history(
    tmp_path, monkeypatch, capsys
) -> None:
    shipped = {"10": "0.1.2", "11": "0.1.3", "12": "0.1.0", "13": "0.1.2"}
    prs = [
        {"number": 11, "title": "revert: #10 (shipped in the next patch)"},
        {"number": 13, "title": "revert: #12 (older than --from)"},
    ]
    late_bug = {
        "number": 21,
        "title": "[BUG] reported after 0.1.3",
        "createdAt": "2026-02-05T00:00:00Z",
        "body": " - Last working release (if this used to work): 0.1.2",
        "labels": [{"name": "type/bug"}],
    }
    backfilled = {
        "number": 22,
        "title": "[BUG] confirmed later",
        "createdAt": "2026-02-06T00:00:00Z",
        "body": " - Last working release (if this used to work): 0.1.1",
        "labels": [{"name": "type/bug"}, {"name": "regression"}],
    }
    queries: list[str] = []

    def run(args, **_):
        if args[:2] == ["git", "rev-parse"]:
            return _completed(
                args, returncode=0 if args[-1][len("refs/tags/v") :] in TAG_DATES else 1
            )
        if args[:2] == ["git", "log"]:
            return _completed(args, TAG_DATES[args[-1][1:]])
        if args[:2] == ["git", "merge-base"]:
            number, tag = args[-2][len("sha-") :], args[-1][1:]
            return _completed(
                args,
                returncode=0
                if _SCRIPT.version_key(shipped[number]) <= _SCRIPT.version_key(tag)
                else 1,
            )
        if args[:3] == ["gh", "pr", "view"]:
            return _completed(args, f"sha-{args[3]}")
        if args[:3] == ["gh", "pr", "list"]:
            queries.append(args[args.index("--search") + 1])
            return _completed(args, json.dumps(prs))
        if "--label" in args:
            return _completed(args, json.dumps([backfilled]))
        queries.append(args[args.index("--search") + 1])
        return _completed(args, json.dumps([late_bug]))

    monkeypatch.setattr(subprocess, "run", run)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(TIMELINE_CHANGELOG, encoding="utf-8")

    main(["--from", "v0.1.1", "--to", "v0.1.2", "--changelog", str(changelog), "--json"])
    rows = {row["release"]: row for row in json.loads(capsys.readouterr().out)}

    assert (rows["0.1.1"]["K"], rows["0.1.2"]["K"]) == (0, 1)
    assert rows["0.1.2"]["evidence_6"] == "#11 reverts #10"
    assert rows["0.1.2"]["K_final"] is True
    assert (rows["0.1.1"]["R_candidates"], rows["0.1.2"]["R_candidates"]) == ([], [])
    assert (rows["0.1.1"]["R"], rows["0.1.2"]["R"]) == ([], [22])
    assert queries and not any(query.split(":", 1)[1].startswith(">=") for query in queries)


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


def test_offline_json_reports_k_as_unmeasured(tmp_path, capsys) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")

    main(
        ["--from", "v0.1.1", "--to", "v0.2.1", "--changelog", str(changelog), "--offline", "--json"]
    )
    rows = json.loads(capsys.readouterr().out)

    assert rows and all(row["K"] is None and row["R"] is None for row in rows)


@pytest.mark.parametrize(
    ("first", "last", "message"),
    [
        ("v0.1.1", "v0.2.2", "[x] --to v0.2.2 is not a released version"),
        ("v0.1.2", "v0.2.1", "[x] --from v0.1.2 is not a released version"),
        ("v0.2.1", "v0.1.1", "[x] --from v0.2.1 is after --to v0.1.1"),
    ],
    ids=["unknown-to", "unknown-from", "reversed"],
)
def test_an_unknown_or_reversed_range_fails_instead_of_picking_another_release(
    tmp_path, capsys, first: str, last: str, message: str
) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "--from",
                first,
                "--to",
                last,
                "--changelog",
                str(changelog),
                "--offline",
                "--scorecard",
            ]
        )

    assert str(raised.value).startswith(message)
    assert capsys.readouterr().out == ""
