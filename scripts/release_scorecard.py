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
  release (#6276 record 7699363806).
  ``--text-match`` adds, for issues filed before that field existed,
  regression wording minus "not a regression" and "regression test"
  phrasing. Candidates never count: the script never confirms a regression.
  Triage confirms one (excluding defects caught on a release candidate) by
  labelling it, and the scorecard lists each confirmed issue's link.

``--scorecard`` prints the #6272 scorecard table for the last release. Only
criteria 2 and 6 are computed here; the others link their own evidence.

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
    r"^\s*[-*]?\s*Last working release \(if this used to work\):\s*(.*)$", re.I | re.M
)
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
    low, high = version_key(first), version_key(last)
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
    ``regression``, whose "Last working release" line names a release
    (#6276 record v2). With *text_match*, for issues filed before that line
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
        ):
            continue
        last_working = last_working_release(issue.get("body"))
        if last_working is None:
            if not text_match:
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


def regressions_confirmed(issues: Iterable[dict], window: list[tuple[str, str]]) -> list[dict]:
    """R: issues triage labelled ``regression`` after a human confirmed them.

    The release is the one after the issue's "Last working release" when that
    names a release in *window* (so a backfilled record lands on the release
    that broke), otherwise the release current when the issue was opened.
    """
    versions = [version for version, _ in window]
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


def scorecard(release: str, row: dict, repo: str) -> str:
    """The #6272 comment table for *release*; criteria 2 and 6 computed, others linked."""
    computed = {
        2: ("met" if not row["B"] and not row["F"] else "not met", row["evidence_2"]),
        6: (
            ("met" if not row["K"] else "not met", row["evidence_6"])
            if row.get("K_final", True) or row["K"]
            else ("pending", "next patch not released yet")
        ),
    }
    lines = [
        f"### APM {release}: 1.0 criteria scorecard",
        "",
        "| # | Criterion | Status | Evidence |",
        "|---|---|---|---|",
    ]
    for number, text in CRITERIA:
        status, evidence = computed.get(number, ("not yet measurable", "see #6272 tracking"))
        lines.append(f"| {number} | {text} | {status} | {evidence} |")
    lines += [
        "",
        f"Regressions (confirmed, label `{CONFIRMED_LABEL}`): {len(row['R'])}"
        + "".join(f"\n- #{n}: https://github.com/{repo}/issues/{n}" for n in row["R"]),
        f"Regression candidates (not counted until triage confirms and labels them): "
        f"{' '.join(f'#{n}' for n in row['R_candidates']) or 'none'}",
        f"Source: `python scripts/release_scorecard.py --to v{release} --scorecard` on {repo}.",
    ]
    return "\n".join(lines)


def _run(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout  # noqa: S603 - fixed gh/git argv, no shell


_SEARCH_CAP = 1000  # GitHub search returns at most 1000 results per query


def _gh_search(
    repo: str, kind: str, qualifier: str, dates: list[tuple[str, str]], fields: str
) -> list[dict]:
    """Every *kind* row with *qualifier* on or after the first tag, one search per release interval."""
    days = [published[:10] for _, published in dates]
    ranges = [f"{low}..{high}" for low, high in itertools.pairwise(days)] + [f">={days[-1]}"]
    rows: dict[int, dict] = {}
    for span in ranges:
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
                    "--search",
                    f"{qualifier}:{span}",
                    "--json",
                    fields,
                ]
            )
        )
        if len(found) >= _SEARCH_CAP:
            raise SystemExit(
                f"[x] gh {kind} search {qualifier}:{span} hit the {_SEARCH_CAP} cap; narrow --from/--to"
            )
        rows.update({row["number"]: row for row in found})
    return list(rows.values())


def _tag_dates(versions: list[str]) -> list[tuple[str, str]]:
    rows = []
    for version in versions:
        date = _run(["git", "log", "-1", "--format=%cI", f"v{version}"]).strip()
        rows.append((version, date))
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
            for version in window:
                check = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                    ["git", "merge-base", "--is-ancestor", oid, f"v{version}"],  # noqa: S607 - git from PATH
                    capture_output=True,
                )
                if oid and check.returncode == 0:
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
    k_rows: list[Rollback] = []
    r_rows: list[dict] = []
    c_rows: list[dict] = []
    if not args.offline and window:
        dates = _tag_dates(window)
        prs = _gh_search(args.repo, "pr", "merged", dates, "number,title")
        k_rows = rollbacks(window, prs, _shipped_in_git(window, args.repo))
        issues = _gh_search(
            args.repo, "issue", "created", dates, "number,title,body,createdAt,labels"
        )
        r_rows = regressions_confirmed(issues, dates)
        c_rows = regression_candidates(issues, dates, text_match=args.text_match)

    table = []
    newest = max((version_key(v) for v in parsed), default=())
    for release in releases:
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
                "K": len(k),
                "K_final": not args.offline and version_key(release.version) < newest,
                "R": r,
                "R_candidates": c,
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
            print(
                f"{row['release']:<8} {row['type']:<5} {row['B']:>3} {row['F']:>3} {k:>3} {len(row['R']):>3}  "
                f"{' '.join(f'#{n}' for n in row['R_candidates']) or '-'}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
