"""release_scorecard (#6276) end to end: main() over a CHANGELOG file, its output and exit."""

from __future__ import annotations

import json
import subprocess

import pytest

from tests.unit.scripts.test_release_scorecard import (
    _SCRIPT,
    ADVISORIES,
    CHANGELOG,
    FORBIDDEN,
    TAG_DATES,
    TIMELINE_CHANGELOG,
    _advisory_api,
    _completed,
    main,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]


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


@pytest.mark.parametrize(
    ("returncode", "line", "status"),
    [
        (0, "oldest untriaged repository advisory: 15 days", "not met"),
        (1, "oldest untriaged repository advisory: not measured", "not measured"),
    ],
    ids=["readable", "forbidden"],
)
def test_the_scorecard_prints_the_advisory_age_and_no_advisory_detail(
    tmp_path, monkeypatch, capfd, returncode: int, line: str, status: str
) -> None:
    advisory_api = _advisory_api(ADVISORIES, returncode=returncode)

    def run(args, **_):
        if args[:2] == ["git", "rev-parse"]:
            return _completed(
                args, returncode=0 if args[-1][len("refs/tags/v") :] in TAG_DATES else 1
            )
        if args[:2] == ["git", "log"]:
            return _completed(args, TAG_DATES[args[-1][1:]])
        if args[:2] == ["gh", "api"]:
            return advisory_api(args)
        return _completed(args, "[]")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(_SCRIPT, "datetime", _FixedNow)
    monkeypatch.chdir(tmp_path)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(TIMELINE_CHANGELOG, encoding="utf-8")

    main(["--from", "v0.1.1", "--to", "v0.1.2", "--changelog", str(changelog), "--scorecard"])
    captured = capfd.readouterr()

    assert line in captured.out.splitlines()
    assert f"| 7 | No security advisory waits more than 14 days for triage | {status} |" in (
        captured.out
    )
    for detail in (
        *(a["ghsa_id"] for a in ADVISORIES),
        *(a["summary"] for a in ADVISORIES),
        "GHSA",
        "HTTP 403",
        FORBIDDEN,
    ):
        assert detail not in captured.out and detail not in captured.err
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["CHANGELOG.md"]


class _FixedNow(_SCRIPT.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 16, 23, 0, tzinfo=tz)


@pytest.mark.parametrize(
    ("created_at", "status", "shown"),
    [
        ("2026-12-02T22:00:00Z", "not met", 14),
        ("2026-12-02T23:00:00Z", "met", 14),
        ("2026-12-03T00:00:00Z", "met", 13),
    ],
    ids=["14d01h-not-met", "14d00h-met", "13d23h-met"],
)
def test_criterion_7_judges_the_unrounded_wait_and_floors_only_the_shown_days(
    tmp_path, monkeypatch, capsys, created_at: str, status: str, shown: int
) -> None:
    advisory_api = _advisory_api([{"created_at": created_at}])

    def run(args, **_):
        if args[:2] == ["git", "rev-parse"]:
            return _completed(
                args, returncode=0 if args[-1][len("refs/tags/v") :] in TAG_DATES else 1
            )
        if args[:2] == ["git", "log"]:
            return _completed(args, TAG_DATES[args[-1][1:]])
        if args[:2] == ["gh", "api"]:
            return advisory_api(args)
        return _completed(args, "[]")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(_SCRIPT, "datetime", _FixedNow)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(TIMELINE_CHANGELOG, encoding="utf-8")

    main(["--from", "v0.1.1", "--to", "v0.1.2", "--changelog", str(changelog), "--scorecard"])
    card = capsys.readouterr().out
    line = f"oldest untriaged repository advisory: {shown} days"

    assert (
        f"| 7 | No security advisory waits more than 14 days for triage | {status} | {line} |"
        in card
    )
    assert line in card.splitlines()
