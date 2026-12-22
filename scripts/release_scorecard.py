"""Per-release 1.0 scorecard inputs from CHANGELOG.md, git tags and GitHub (#6276).

Prints, for every release from --from to --to (tags vX.Y.Z), four counts:

* B -- breaking or upgrade-note bullets: top-level bullets under a
  ``### Breaking changes and upgrade notes`` or ``### Upgrade notes`` heading.
* F -- non-fix bullets in a PATCH release: top-level bullets under
  ``### Added``, ``### Changed`` or ``### Deprecated`` (criterion 2 of #6272:
  patches carry fixes only).
* K -- next-patch rollbacks: a change shipped in release X and reverted or
  restored in the patch after X. A merged PR whose title starts with
  ``revert`` and names the reverted PR, or whose title says ``as in X``,
  counts when tag ancestry shows the reverted change in X and the revert in
  the next patch.
* R -- confirmed regressions: issues triage labelled ``regression`` after a
  human confirmed them (worked in N-1, broke in N, evidence link in the
  issue), attributed to the release after their "Last working release".
* R candidates -- bug issues reported while X was current whose
  bug-template line "Last working release (if this used to work):" names a
  release, minus those whose "APM Version" is a release candidate or other
  pre-release (#6276 record 7699363806).
  ``--text-match`` adds, for issues filed before that field existed,
  regression wording minus "not a regression" and "regression test"
  phrasing. Candidates never count: the script never confirms a regression.
  Triage confirms one (excluding defects caught on a release candidate) by
  labelling it, and the scorecard lists each confirmed issue's link.

Shipping releases and report attribution use the window plus its tagged
neighbours: the release before --from absorbs older changes, and the release
after --to supplies the next-patch rollbacks and the reports filed after --to.
An older --to therefore gets the same K and R as it did when it was current.

``--scorecard`` prints the #6272 scorecard table for the last release. Only
criteria 2 (patch releases only), 6 and 7 are computed here; the others link
their own evidence. --offline measures B and F only and prints K, R and the
advisory age as not measured, never as zero. Every output carries the R caveat
(``CAVEAT``).

Criterion 7 (#6278) reads the repository security advisories in ``triage``
state through the GitHub repository security advisories API, when the script
runs, and prints one line: "oldest untriaged repository advisory: N days". Only
each advisory's ``created_at`` is requested, so no identifier, title or detail
reaches the output. No advisory in triage is 0 days; a token that cannot read
advisories prints "not measured", never 0. Reports routed to MSRC through
SECURITY.md follow MSRC's own timeline and are not counted.

Needs ``git`` and, unless --offline, an authenticated ``gh``. ASCII output only.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

_RELEASE_HEADING = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.M)
_SECTION_HEADING = re.compile(r"^### (.+?)\s*$")
_BREAKING_SECTIONS = {"breaking changes and upgrade notes", "upgrade notes", "breaking changes"}
_NON_FIX_SECTIONS = {"added", "changed", "deprecated"}
_PR_REF = re.compile(r"#(\d+)")
_REVERT_TITLE = re.compile(r"^\s*revert\b", re.I)
_AS_IN = re.compile(r"\bas in (\d+\.\d+\.\d+)\b", re.I)
_REGRESSION = re.compile(
    r"\bregress(?:ion|ed|es)?\b|used to work|worked (?:in|on|with|before)|"
    r"no longer works|stopped working|broke(?:n)? (?:in|by|after|since)|after upgrad",
    re.I,
)
_NOT_REGRESSION = re.compile(
    r"regression (?:test|tests|cell|cells|case|cases|check|coverage|trap|window)|"
    r"not (?:a|the) regression|neither is a regression|no regression|regression would|"
    r"so a regression|regression or runner",
    re.I,
)
_NOISE_TITLE = re.compile(r"^\s*(test|\[test\]|\[flake\]|flake|ci:|\[ci\]|\[epic\])", re.I)
_BUG_LABELS = {"bug", "type/bug"}
CONFIRMED_LABEL = "regression"  # applied by triage only, after a human confirms with evidence
# The bug template's Environment line: " - Last working release (if this used to work): 0.39.2".
_LAST_WORKING = re.compile(
    r"^[ \t]*[-*]?[ \t]*Last working release \(if this used to work\):[ \t]*(.*)$", re.I | re.M
)
# The bug template's "APM Version" line; a pre-release there means a release candidate caught it.
_APM_VERSION = re.compile(r"^[ \t]*[-*]?[ \t]*APM Version:[ \t]*(.*)$", re.I | re.M)
# A pre-release label is attached to the version and numbered (0.3.0-rc.1, 0.41.0b2), so
# prose after a version ("0.40.3 binary", "0.40.3 as installed") never reads as one. A "v"
# prefix (v0.41.0rc1) is allowed: no digit or dot may precede the version.
_PRERELEASE = re.compile(
    r"(?<![\d.])\d+\.\d+\.\d+[-.]?(?:rc|alpha|beta|dev|pre|a|b)[-.]?\d+\b", re.I
)
CAVEAT = (
    "R counts only issues labelled `regression`, which triage applies after a human confirms "
    "them. R confirmed 0 does NOT mean no regressions: a regression without a labelled issue, "
    "such as one undone by a next-patch rollback, shows only as K."
)
OFFLINE = "not measured (offline)"
NOT_MEASURED = "not measured"
TRIAGE_LIMIT = timedelta(days=14)  # criterion 7: more than this is "not met"
ADVISORY_LINE = "oldest untriaged repository advisory: {}"
_VERSION = re.compile(r"v?(\d+\.\d+\.\d+)")
_PLACEHOLDER = re.compile(r"\be\.g\.", re.I)

CRITERIA = (
    (1, "Every frozen surface is listed on one public page, with its compatibility rule"),
    (2, "No breaking or upgrade-note entry, and no feature, in a patch release"),
    (3, "Every breaking change was announced 2 or more minor releases earlier"),
    (4, "Upgrade-from-previous-release tests are green for every frozen surface"),
    (5, "Real-harness checks are green for every supported harness"),
    (6, "No frozen-surface change needed a rollback in the next patch"),
    (7, "No security advisory waits more than 14 days for triage"),
    (8, "The release stays within its install and no-op install performance budget"),
    (9, "Every planned pre-1.0 breaking change has landed or moved past 1.0"),
)


@dataclass
class Release:
    version: str
    line: int
    bullets: dict[str, list[tuple[int, str]]] = field(default_factory=dict)

    @property
    def is_patch(self) -> bool:
        return not self.version.endswith(".0")

    def count(self, sections: set[str]) -> list[tuple[int, str]]:
        return [b for name, items in self.bullets.items() if name in sections for b in items]


def parse_changelog(text: str) -> dict[str, Release]:
    """Every ``## [X.Y.Z]`` section, with its top-level bullets per ``###`` heading."""
    releases: dict[str, Release] = {}
    current: Release | None = None
    section = ""
    for number, line in enumerate(text.splitlines(), start=1):
        match = _RELEASE_HEADING.match(line)
        if match:
            current = releases.setdefault(match.group(1), Release(match.group(1), number))
            section = ""
            continue
        if line.startswith("## "):
            current = None
            continue
        if current is None:
            continue
        heading = _SECTION_HEADING.match(line)
        if heading:
            section = heading.group(1).strip().lower()
            continue
        if section and line.startswith("- "):
            current.bullets.setdefault(section, []).append((number, line[2:].strip()))
    return releases


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.lstrip("v").split("."))


def releases_between(releases: dict[str, Release], first: str, last: str) -> list[Release]:
    """Releases from *first* to *last*; both must be released versions, in order."""
    for flag, version in (("--from", first), ("--to", last)):
        if version.lstrip("v") not in releases:
            raise SystemExit(f"[x] {flag} {version} is not a released version in the changelog")
    low, high = version_key(first), version_key(last)
    if low > high:
        raise SystemExit(f"[x] --from {first} is after --to {last}")
    chosen = [r for r in releases.values() if low <= version_key(r.version) <= high]
    return sorted(chosen, key=lambda r: version_key(r.version))


@dataclass(frozen=True)
class Rollback:
    release: str
    reverted: str
    by: str
    title: str


def rollbacks(
    window: list[str],
    merged_prs: Iterable[dict],
    shipped_in: Callable[[str], str | None],
) -> list[Rollback]:
    """K: changes shipped in X and reverted or restored in the next patch of X.

    *window* is the ordered release list, *merged_prs* rows have ``number`` and
    ``title``, and *shipped_in* maps a PR number to the first release in
    *window* whose tag contains its merge commit (fake in tests).
    """
    found: list[Rollback] = []
    for pr in merged_prs:
        if not (_REVERT_TITLE.match(pr["title"]) or _AS_IN.search(pr["title"])):
            continue
        by_release = shipped_in(str(pr["number"]))
        if by_release is None or by_release not in window:
            continue
        index = window.index(by_release)
        if index == 0 or version_key(by_release)[-1] == 0:
            continue  # only a patch can roll back its predecessor
        previous = window[index - 1]
        title = pr["title"]
        if _REVERT_TITLE.match(title):
            for ref in _PR_REF.findall(title):
                if ref != str(pr["number"]) and shipped_in(ref) == previous:
                    found.append(Rollback(previous, f"#{ref}", f"#{pr['number']}", title))
        elif (as_in := _AS_IN.search(title)) and version_key(as_in.group(1)) < version_key(
            previous
        ):
            found.append(Rollback(previous, "behaviour of " + previous, f"#{pr['number']}", title))
    return found


def last_working_release(body: str | None) -> str | None:
    """The bug template's "Last working release" answer, or None when absent, empty or untouched."""
    match = _LAST_WORKING.search(body or "")
    if not match or _PLACEHOLDER.search(match.group(1)):
        return None
    version = _VERSION.search(match.group(1))
    return version.group(1) if version else None


def reported_on_prerelease(body: str | None) -> bool:
    """Whether the bug template's "APM Version" names a release candidate or other pre-release."""
    match = _APM_VERSION.search(body or "")
    return (
        bool(match)
        and not _PLACEHOLDER.search(match.group(1))
        and bool(_PRERELEASE.search(match.group(1)))
    )


def _current_release(created_at: str, window: list[tuple[str, str]]) -> str | None:
    current = None
    for version, published in window:
        if published <= created_at:
            current = version
    return current


def _labels(issue: dict) -> set[str]:
    return {label["name"] for label in issue.get("labels", [])}


def regression_candidates(
    issues: Iterable[dict], window: list[tuple[str, str]], *, text_match: bool = False
) -> list[dict]:
    """R candidates, by the release current when each bug issue was opened.

    A candidate is a ``type/bug`` (or ``bug``) issue, not yet labelled
    ``regression`` and not reported on a release candidate, whose "Last
    working release" line names a release (#6276 record v3). With *text_match*, for issues filed before that line
    existed, regression wording counts instead, minus "not a regression" and
    "regression test" phrasing. *window* is ``[(version, published_at_iso),
    ...]`` in release order.
    """
    out = []
    for issue in issues:
        labels = _labels(issue)
        if (
            CONFIRMED_LABEL in labels
            or not labels & _BUG_LABELS
            or _NOISE_TITLE.match(issue["title"])
            or reported_on_prerelease(issue.get("body"))
        ):
            continue
        last_working = last_working_release(issue.get("body"))
        if last_working is None:
            # The field's own label says "used to work"; text matching is only for older reports.
            if not text_match or _LAST_WORKING.search(issue.get("body") or ""):
                continue
            text = _NOT_REGRESSION.sub("", f"{issue['title']}\n{issue.get('body') or ''}")
            if not _REGRESSION.search(text):
                continue
        current = _current_release(issue["createdAt"], window)
        if current is not None:
            out.append(
                {"release": current, "number": issue["number"], "last_working": last_working}
            )
    return out


def regressions_confirmed(
    issues: Iterable[dict],
    window: list[tuple[str, str]],
    releases: list[str] | None = None,
) -> list[dict]:
    """R: issues triage labelled ``regression`` after a human confirmed them.

    The release is the one after the issue's "Last working release" in
    *releases* (every known release, oldest first; defaults to *window*), so a
    backfilled record lands on the release that broke. Otherwise it is the
    release current when the issue was opened. Callers filter the result to the
    releases they display.
    """
    versions = releases if releases is not None else [version for version, _ in window]
    out = []
    for issue in issues:
        if CONFIRMED_LABEL not in _labels(issue):
            continue
        last_working = last_working_release(issue.get("body"))
        if last_working in versions[:-1]:
            release = versions[versions.index(last_working) + 1]
        else:
            release = _current_release(issue["createdAt"], window)
        if release is not None:
            out.append({"release": release, "number": issue["number"]})
    return out


def oldest_untriaged_wait(created: Iterable[str], now: datetime) -> timedelta:
    """How long the oldest advisory in triage has waited at *now*, unrounded; 0 when none is."""
    return max([timedelta(0), *(now - datetime.fromisoformat(stamp) for stamp in created)])


def triage_advisory_age(repo: str, now: datetime) -> timedelta | None:
    """Criterion 7 (#6278): how long the oldest triage-state repository advisory has waited.

    Requests each advisory's ``created_at`` only, so no identifier or title is
    read. A failed or forbidden read returns None (not measured), never 0.
    """
    try:
        read = subprocess.run(  # noqa: S603 - fixed gh argv, no shell
            [  # noqa: S607 - gh from PATH
                "gh",
                "api",
                "--paginate",
                f"repos/{repo}/security-advisories?state=triage&per_page=100",
                "--jq",
                ".[].created_at",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if read.returncode != 0:
            return None
        return oldest_untriaged_wait(read.stdout.split(), now)
    except (OSError, ValueError, TypeError):
        return None


def _criterion_7(row: dict) -> tuple[tuple[str, str], str]:
    """Criterion 7's (status, evidence) cell and its advisory line."""
    if not row.get("measured", True):
        return (OFFLINE, "rerun without --offline"), ADVISORY_LINE.format(OFFLINE)
    seconds = row.get("advisory_wait_seconds")
    if seconds is None:
        cell = (NOT_MEASURED, "the token cannot read repository security advisories")
        return cell, ADVISORY_LINE.format(NOT_MEASURED)
    # Judge the unrounded wait; whole days are for display only, so 14 days and
    # 1 hour is "not met" even though it shows as 14 days.
    wait = timedelta(seconds=seconds)
    line = ADVISORY_LINE.format(f"{wait.days} days")
    return ("met" if wait <= TRIAGE_LIMIT else "not met", line), line


def scorecard(release: str, row: dict, repo: str) -> str:
    """The #6272 comment table for *release*; criteria 2, 6 and 7 computed, others linked."""
    measured = row.get("measured", True)
    if row.get("type") == "minor":
        criterion_2 = ("not applicable", "minor release; criterion 2 covers patch releases")
    else:
        criterion_2 = ("met" if not row["B"] and not row["F"] else "not met", row["evidence_2"])
    if not measured:
        criterion_6 = (OFFLINE, "rerun without --offline")
    elif row.get("K_final", True) or row["K"]:
        criterion_6 = ("met" if not row["K"] else "not met", row["evidence_6"])
    else:
        criterion_6 = ("pending", "next patch not released yet")
    criterion_7, advisory_line = _criterion_7(row)
    computed = {2: criterion_2, 6: criterion_6, 7: criterion_7}
    lines = [
        f"### APM {release}: 1.0 criteria scorecard",
        "",
        "| # | Criterion | Status | Evidence |",
        "|---|---|---|---|",
    ]
    for number, text in CRITERIA:
        status, evidence = computed.get(number, ("not yet measurable", "see #6272 tracking"))
        lines.append(f"| {number} | {text} | {status} | {evidence} |")
    if row["R"] is None:
        confirmed = f"Regressions (confirmed, label `{CONFIRMED_LABEL}`): {OFFLINE}"
        candidates = f"Regression candidates: {OFFLINE}"
    else:
        confirmed = (
            f"Regressions (confirmed, label `{CONFIRMED_LABEL}`): {len(row['R'])}"
            + "".join(f"\n- #{n}: https://github.com/{repo}/issues/{n}" for n in row["R"])
        )
        candidates = (
            "Regression candidates (not counted until triage confirms and labels them): "
            f"{' '.join(f'#{n}' for n in row['R_candidates']) or 'none'}"
        )
    lines += [
        "",
        advisory_line,
        confirmed,
        candidates,
        CAVEAT,
        f"Source: `python scripts/release_scorecard.py --to v{release} --scorecard` on {repo}.",
    ]
    return "\n".join(lines)


def _run(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout  # noqa: S603 - fixed gh/git argv, no shell


_SEARCH_CAP = 1000  # GitHub search returns at most 1000 results per query


def _gh_list(repo: str, kind: str, selector: list[str], fields: str, span: str) -> list[dict]:
    """One ``gh <kind> list`` call; reaching the search cap fails instead of truncating."""
    state = ["--state", "merged"] if kind == "pr" else ["--state", "all"]
    found = json.loads(
        _run(
            [
                "gh",
                kind,
                "list",
                "--repo",
                repo,
                *state,
                "--limit",
                str(_SEARCH_CAP),
                *selector,
                "--json",
                fields,
            ]
        )
    )
    if len(found) >= _SEARCH_CAP:
        raise SystemExit(
            f"[x] gh {kind} search {span} hit the {_SEARCH_CAP} cap; narrow --from/--to"
        )
    return found


def _gh_search(
    repo: str,
    kind: str,
    qualifier: str,
    dates: list[tuple[str, str]],
    fields: str,
    *,
    bounded: bool = False,
) -> list[dict]:
    """Every *kind* row with *qualifier* from the first tag, one search per release interval.

    With *bounded*, the last date in *dates* closes the range (the release after
    ``--to``); otherwise the last interval is open-ended.
    """
    days = [published[:10] for _, published in dates]
    ranges = [f"{low}..{high}" for low, high in itertools.pairwise(days)]
    if not bounded or not ranges:
        ranges.append(f">={days[-1]}")
    rows: dict[int, dict] = {}
    for span in ranges:
        query = f"{qualifier}:{span}"
        found = _gh_list(repo, kind, ["--search", query], fields, query)
        rows.update({row["number"]: row for row in found})
    return list(rows.values())


def _has_tag(version: str) -> bool:
    check = subprocess.run(  # noqa: S603 - fixed git argv, no shell
        ["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}"],  # noqa: S607 - git from PATH
        capture_output=True,
    )
    return check.returncode == 0


def _timeline(ordered: list[str], window: list[str]) -> tuple[list[str], str | None]:
    """*window* plus its tagged neighbours, and the tagged release after ``--to`` (or None).

    The release before ``--from`` absorbs older changes, so they never look
    shipped in the first displayed release; the one after ``--to`` holds the
    next-patch rollbacks and the reports that belong to it.
    """
    first, last = ordered.index(window[0]), ordered.index(window[-1])
    before = ordered[first - 1] if first > 0 and _has_tag(ordered[first - 1]) else None
    after = ordered[last + 1] if last + 1 < len(ordered) and _has_tag(ordered[last + 1]) else None
    return [v for v in (before, *window, after) if v is not None], after


def _tag_dates(versions: list[str]) -> list[tuple[str, str]]:
    rows = []
    for version in versions:
        date = _run(["git", "log", "-1", "--format=%cI", f"v{version}"]).strip()
        utc = datetime.fromisoformat(date).astimezone(UTC)
        rows.append((version, utc.strftime("%Y-%m-%dT%H:%M:%SZ")))
    return rows


def _shipped_in_git(window: list[str], repo: str) -> Callable[[str], str | None]:
    cache: dict[str, str | None] = {}

    def shipped_in(number: str) -> str | None:
        if number not in cache:
            oid = _run(
                [
                    "gh",
                    "pr",
                    "view",
                    number,
                    "--repo",
                    repo,
                    "--json",
                    "mergeCommit",
                    "-q",
                    ".mergeCommit.oid",
                ]
            ).strip()
            cache[number] = None
            for version in window if oid else []:
                check = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                    ["git", "merge-base", "--is-ancestor", oid, f"v{version}"],  # noqa: S607 - git from PATH
                    capture_output=True,
                )
                if check.returncode not in (0, 1):
                    raise SystemExit(
                        f"[x] git merge-base --is-ancestor {oid} v{version} exited "
                        f"{check.returncode}; fetch full history and tags, then rerun"
                    )
                if check.returncode == 0:
                    cache[number] = version
                    break
        return cache[number]

    return shipped_in


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="first", default="v0.38.0")
    parser.add_argument("--to", dest="last", required=True)
    parser.add_argument("--changelog", default="CHANGELOG.md")
    parser.add_argument("--repo", default="microsoft/apm")
    parser.add_argument("--offline", action="store_true", help="B and F only; no gh calls")
    parser.add_argument("--scorecard", action="store_true", help="print the #6272 table for --to")
    parser.add_argument(
        "--text-match",
        action="store_true",
        help="R also from regression wording (pre-field issues)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    parsed = parse_changelog(Path(args.changelog).read_text(encoding="utf-8"))
    releases = releases_between(parsed, args.first, args.last)
    window = [r.version for r in releases]
    measured = not args.offline and bool(window)
    k_rows: list[Rollback] = []
    r_rows: list[dict] = []
    c_rows: list[dict] = []
    after: str | None = None
    if measured:
        ordered = sorted(parsed, key=version_key)
        timeline, after = _timeline(ordered, window)
        dates = _tag_dates(timeline)
        searched = dates[timeline.index(window[0]) :]
        prs = _gh_search(args.repo, "pr", "merged", searched, "number,title", bounded=bool(after))
        k_rows = rollbacks(timeline, prs, _shipped_in_git(timeline, args.repo))
        fields = "number,title,body,createdAt,labels"
        issues = _gh_search(args.repo, "issue", "created", searched, fields, bounded=bool(after))
        labelled = _gh_list(
            args.repo, "issue", ["--label", CONFIRMED_LABEL], fields, f"label:{CONFIRMED_LABEL}"
        )
        r_rows = regressions_confirmed(labelled, dates, ordered)
        c_rows = regression_candidates(issues, dates, text_match=args.text_match)
    wait = triage_advisory_age(args.repo, datetime.now(UTC)) if measured else None
    advisory_wait_seconds = None if wait is None else wait.total_seconds()

    table = []
    for index, release in enumerate(releases):
        b = release.count(_BREAKING_SECTIONS)
        f = release.count(_NON_FIX_SECTIONS) if release.is_patch else []
        k = [row for row in k_rows if row.release == release.version]
        r = [row["number"] for row in r_rows if row["release"] == release.version]
        c = [row["number"] for row in c_rows if row["release"] == release.version]
        table.append(
            {
                "release": release.version,
                "type": "patch" if release.is_patch else "minor",
                "B": len(b),
                "F": len(f),
                "K": len(k) if measured else None,
                "K_final": measured and (index + 1 < len(releases) or after is not None),
                "measured": measured,
                "R": r if measured else None,
                "R_candidates": c if measured else None,
                "advisory_wait_seconds": advisory_wait_seconds,
                "evidence_2": ", ".join(f"CHANGELOG.md:{line}" for line, _ in b + f)
                or "CHANGELOG.md",
                "evidence_6": ", ".join(f"{row.by} reverts {row.reverted}" for row in k) or "none",
            }
        )

    if args.json:
        print(json.dumps(table, indent=2))
    elif args.scorecard and table:
        print(scorecard(table[-1]["release"], table[-1], args.repo))
    else:
        print("release  type   B   F   K   R  R-candidates")
        for row in table:
            k = row["K"] if row["K_final"] or row["K"] else "n/a"
            r = "n/a" if row["R"] is None else len(row["R"])
            candidates = (
                "n/a"
                if row["R_candidates"] is None
                else " ".join(f"#{n}" for n in row["R_candidates"]) or "-"
            )
            print(
                f"{row['release']:<8} {row['type']:<5} {row['B']:>3} {row['F']:>3} {k:>3} {r:>3}  "
                f"{candidates}"
            )
        print()
        print(CAVEAT if measured else f"R: {OFFLINE}. {CAVEAT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
