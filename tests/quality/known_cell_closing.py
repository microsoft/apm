"""Rule H4: a pull request that closes an issue a strict known cell cites flips that cell (#4565).

When a PR closes ("Fixes #N") an issue that a strict known cell still cites,
the next snapshot refresh records the issue as closed and every later PR goes
red on ``test_known_cells_cite_open_issues.py``. This gate fails the closing PR
itself instead. CI passes the PR body and the PR's commit messages (a merge
commit lands them on main, where their closing keywords close issues too),
read from git over the PR's own commits, base tip..head: every commit the
head reaches and the fresh base tip does not (#5682; the pull request commits
API lists at most 250). The event's commit count is not capped, so git's count
must always equal it:

    python -m tests.quality.known_cell_closing BODY_FILE --head-sha SHA --base-tip REF \
        --commit-count N

``--commits FILE --commit-count N`` (one JSON string per line) still reads a
prepared list.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from markdown_it import MarkdownIt

from tests.quality.known_cell_issues import REPO, known_cells

# GitHub's closing keywords, then "#N" or "<owner>/<repo>#N"; one issue per keyword.
_CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<n>\d+)\b",
    re.IGNORECASE,
)
# Inline children -> text. Emphasis and link markup are transparent; a dropped
# code span or inline HTML leaves a barrier so it cannot splice a keyword.
_INLINE = {"softbreak": "\n", "hardbreak": "\n", "code_inline": "\x00", "html_inline": "\x00"}


def _prose(markdown: str) -> str:
    """The rendered text of *markdown*: code spans, code blocks and HTML link no issue."""
    return "\n".join(
        "".join(
            child.content if child.type == "text" else _INLINE.get(child.type, "")
            for child in token.children or ()
        )
        for token in MarkdownIt("commonmark").parse(markdown)
        if token.type == "inline"
    )


def closed_issues(body: str) -> set[int]:
    """Issue numbers of ``REPO`` that *body* closes through a closing keyword."""
    text = _prose(body)
    return {
        int(match["n"])
        for match in _CLOSING.finditer(text)
        if match["repo"] is None or match["repo"].lower() == REPO
    }


def cells_closed_by(closed: set[int], cells: dict[str, str]) -> dict[str, str]:
    """``{cell: "#<issue>"}`` for every strict known cell citing an issue in *closed*."""
    return {
        label: tracking
        for label, tracking in cells.items()
        if re.fullmatch(r"#\d+", tracking) and int(tracking[1:]) in closed
    }


def report(texts: list[str]) -> int:
    """Print the H4 verdict over *texts* (PR body, commit messages); 1 on a violation."""
    closed = set().union(*map(closed_issues, texts))
    offenders = cells_closed_by(closed, known_cells()) if closed else {}
    if not offenders:
        print(f"[+] H4: no strict known cell cites an issue this PR closes {sorted(closed)}")
        return 0
    print("[x] H4: this PR closes issues that strict known cells still cite:")
    for label, tracking in offenders.items():
        print(f"    {label} -> {tracking}")
    print(
        "    Flip each cell to required (or re-key it to an open issue) in this PR, then run "
        "'python -m tests.quality.known_cell_issues --write'."
    )
    return 1


def commit_messages(jsonl: str, expected: int) -> list[str]:
    """One JSON string per line (``gh api --jq '.[].commit.message | @json'``)."""
    messages = [json.loads(line) for line in jsonl.splitlines() if line.strip()]
    if len(messages) != expected:
        raise SystemExit(
            f"[x] H4: read {len(messages)} of the PR's {expected} commit messages "
            "(the API lists at most 250); cannot check them, failing closed"
        )
    return messages


# A count problem is not an H4 finding: the base may have advanced past PR commits.
_RERUN_AFTER_BASE_SYNC = (
    "this is a commit-count mismatch, not a known-cell finding: rerun the job after "
    "syncing the PR with its base (a base that now reaches PR commits changes the "
    "count). Failing closed"
)


def _git(*args: str, cwd: Path | None = None) -> str:
    """``git <args>``'s stdout; a failure fails H4 closed, naming the command."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
    except OSError as exc:
        raise SystemExit(f"[x] H4: could not run git ({exc}); failing closed") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()[-1:] or [""]
        raise SystemExit(
            f"[x] H4: 'git {' '.join(args)}' failed ({detail[0]}); cannot read this PR's "
            "commits, failing closed"
        )
    return result.stdout


def git_commit_messages(
    head_sha: str, base_tip: str, reported: int | None = None, cwd: Path | None = None
) -> list[str]:
    """The full message of every commit in *base_tip*..*head_sha*.

    That is every commit the head reaches and the base tip does not, so a
    criss-cross history with several merge-bases never counts the base's own
    commits. Merge commits included (they land on main too). ``rev-list
    --count`` must equal the parsed messages and be at least 1, and always
    equal *reported* (the event's commit count, which is never capped; only
    the commits API LIST is). Fails closed on a shallow clone, an
    unresolvable head or base, or a range without a merge-base.
    """
    if _git("rev-parse", "--is-shallow-repository", cwd=cwd).strip() != "false":
        raise SystemExit(
            "[x] H4: the checkout is shallow, so this PR's commits cannot be read in full; "
            "the Lint job needs fetch-depth: 0. Failing closed"
        )
    for name, rev in (("head", head_sha), ("base tip", base_tip)):
        if not rev:
            raise SystemExit(f"[x] H4: no {name} commit was given; failing closed")
        _git("cat-file", "-e", f"{rev}^{{commit}}", cwd=cwd)
    _git("merge-base", base_tip, head_sha, cwd=cwd)  # unrelated histories fail closed
    span = f"{base_tip}..{head_sha}"
    count = int(_git("rev-list", "--count", span, cwd=cwd).strip() or "0")
    # -z terminates each message with NUL; %B is the raw message, trailers included.
    messages = _git("log", "-z", "--format=%B", span, cwd=cwd).split("\0")[:-1]
    if count < 1 or len(messages) != count:
        raise SystemExit(
            f"[x] H4: read {len(messages)} commit messages but git counts {count} commits in "
            f"this PR; {_RERUN_AFTER_BASE_SYNC}"
        )
    if reported is not None and reported != count:
        raise SystemExit(
            f"[x] H4: git counts {count} commits in this PR but the pull request reports "
            f"{reported}; {_RERUN_AFTER_BASE_SYNC}"
        )
    return messages


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.quality.known_cell_closing")
    parser.add_argument("texts", nargs="*", help="Markdown files (PR body); stdin if none")
    parser.add_argument("--commits", help="commit messages, one JSON string per line")
    parser.add_argument("--commit-count", type=int, help="the PR's commit count")
    parser.add_argument("--head-sha", help="read the PR's commits from git: its head commit")
    parser.add_argument("--base-tip", help="with --head-sha: the freshly fetched base tip")
    args = parser.parse_args(argv)
    if args.commits is not None and args.head_sha is not None:
        parser.error("--commits and --head-sha are alternatives")
    if args.commits is not None and args.commit_count is None:
        parser.error("--commits and --commit-count go together")
    if (args.head_sha is None) != (args.base_tip is None):
        parser.error("--head-sha and --base-tip go together")
    if args.commit_count is not None and args.commits is None and args.head_sha is None:
        parser.error("--commit-count needs --commits or --head-sha")
    texts = [Path(arg).read_text(encoding="utf-8") for arg in args.texts]
    if not args.texts and args.commits is None and args.head_sha is None:
        texts = [sys.stdin.read()]
    if args.commits is not None:
        jsonl = Path(args.commits).read_text(encoding="utf-8")
        texts += commit_messages(jsonl, args.commit_count)
    if args.head_sha is not None:
        texts += git_commit_messages(args.head_sha, args.base_tip, args.commit_count)
    return report(texts)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
