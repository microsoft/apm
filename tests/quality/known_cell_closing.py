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
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import yaml
from markdown_it import MarkdownIt

from tests.quality.known_cell_issues import (
    REPO,
    Transport,
    _gh_graphql,
    known_cells,
    tree_known_cells,
)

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


def report(
    texts: list[str],
    closing: Iterable[int] = (),
    cells: Callable[[], dict[str, str]] | None = None,
) -> int:
    """Print the H4 verdict over *texts* (PR body, commit messages); 1 on a violation.

    *closing* adds the issues GitHub links as closed by the PR
    (``closingIssuesReferences``); *cells* reads the known cells of the tree
    being judged (default: this checkout).
    """
    closed = set().union(*map(closed_issues, texts)) | set(closing)
    offenders = cells_closed_by(closed, (cells or known_cells)()) if closed else {}
    if not offenders:
        print(f"[+] H4: no strict known cell cites an issue this PR closes {sorted(closed)}")
        return 0
    for issue in sorted({int(tracking[1:]) for tracking in offenders.values()}):
        citing = ", ".join(label for label, t in offenders.items() if t == f"#{issue}")
        print(
            f"[x] This PR closes #{issue}, but known cells still cite it: {citing}. Flip them in this PR."
        )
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


# Credentials a lander holds; no subprocess that reads a PR's content gets them.
_TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_APM_PAT", "ADO_APM_PAT")


def _tokenless_env() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name not in _TOKENS}


def _git(*args: str, cwd: Path | None = None) -> str:
    """``git <args>``'s stdout; a failure fails H4 closed, naming the command."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=_tokenless_env(),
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


# -- the merged tree: merge queue, merge train, main push and the lander -------
# A PR judged only at PR time is judged against the main it was tested on; one
# that lands later (an admin merge, a train) may meet a known cell another PR
# added since. These modes judge the tree that lands, for the PRs it carries.

_QUEUE_REF = re.compile(r"^(?:refs/heads/)?gh-readonly-queue/[^/]+/pr-(?P<pr>\d+)-[0-9a-f]{7,64}$")
# A train member's trailer (scripts/merge_queue/train.py) and a merged PR's subject.
_TRAIN_PR = re.compile(r"^Apm-Train: \S+ k=\d+ pr=#(?P<pr>\d+)\b", re.MULTILINE)
# Admin and train merges write "Merge #N: <title>"; GitHub's default merge commit
# (and the merge queue's) writes "Merge pull request #N from <head>".
_MERGE_PR = re.compile(r"^Merge (?:#(?P<pr>\d+):|pull request #(?P<gh>\d+) from )")
# GitHub caps a connection page at 100 nodes; longer commit lists are paged.
_PAGE = 100


def pr_from_queue_ref(ref: str) -> int:
    """The PR a merge-queue ref (``gh-readonly-queue/<base>/pr-<N>-<sha>``) carries."""
    match = _QUEUE_REF.match(ref)
    if match is None:
        raise SystemExit(f"[x] H4: {ref!r} is not a merge-queue ref; failing closed")
    return int(match["pr"])


def prs_in_range(base: str, head: str, cwd: Path | None = None) -> list[int]:
    """The PRs *base*..*head* lands: train trailers and ``Merge #N:`` subjects (first parents)."""
    log = _git("log", "--first-parent", "-z", "--format=%B", f"{base}..{head}", cwd=cwd)
    prs: set[int] = set()
    for message in log.split("\0"):
        prs.update(int(m["pr"]) for m in _TRAIN_PR.finditer(message))
        subject = _MERGE_PR.match(message)
        if subject:
            prs.add(int(subject["pr"] or subject["gh"]))
    return sorted(prs)


def pull_request_query(pr: int, repo: str = REPO, after: str | None = None) -> str:
    """One GraphQL query: the PR's body and closing references, and a page of its commits.

    *after* reads the next page of commits only (GitHub pages at 100 nodes).
    """
    owner, name = repo.split("/", 1)
    page = f'first: {_PAGE}, after: "{after}"' if after else f"first: {_PAGE}"
    head = (
        ""
        if after
        else (
            "body closingIssuesReferences(first: 100) { nodes { number repository { nameWithOwner } } } "
        )
    )
    return (
        f'{{ repository(owner: "{owner}", name: "{name}") {{ pullRequest(number: {pr}) {{ {head}'
        f"commits({page}) {{ pageInfo {{ hasNextPage endCursor }} "
        "nodes { commit { message } } } } } }"
    )


def _pull_request(pr: int, transport: Transport, after: str | None = None) -> Mapping:
    try:
        payload: Mapping = transport(pull_request_query(pr, after=after))
    except (RuntimeError, OSError) as error:
        raise SystemExit(f"[x] H4: could not read PR #{pr} ({error}); failing closed") from error
    found = ((payload.get("data") or {}).get("repository") or {}).get("pullRequest")
    if payload.get("errors") or not isinstance(found, dict):
        detail = payload.get("errors") or "no pull request in the reply"
        raise SystemExit(f"[x] H4: could not read PR #{pr} ({detail}); failing closed")
    return found


def pull_request_closings(
    pr: int, transport: Transport = _gh_graphql
) -> tuple[set[int], list[str]]:
    """``(closing issue numbers, [body, *commit messages])`` of *pr*.

    GitHub's ``closingIssuesReferences`` (keywords in the body and issues linked
    in the UI) for this repository; the texts let the keyword scan add what a
    commit message closes when it lands. One query, plus one per further 100
    commits. Fails closed on any error.
    """
    found = _pull_request(pr, transport)
    closing = {
        node["number"]
        for node in found["closingIssuesReferences"]["nodes"]
        if str(node["repository"]["nameWithOwner"]).lower() == REPO
    }
    texts = [found.get("body") or ""]
    commits = found["commits"]
    while True:
        texts += [node["commit"]["message"] for node in commits["nodes"]]
        if not commits["pageInfo"]["hasNextPage"]:
            return closing, texts
        commits = _pull_request(pr, transport, commits["pageInfo"]["endCursor"])["commits"]


# The data the known cells of a tree are read from (tree_known_cells parses it).
_TREE_PATHS = ("tests",)
_REGULAR_FILE_MODES = (b"100644", b"100755")


def _git_bytes(*args: str, cwd: Path | None, stdin: bytes | None = None) -> bytes:
    out = subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=cwd,
        env=_tokenless_env(),
        input=stdin,
        capture_output=True,
        check=False,
    )
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"[x] H4: 'git {args[0]}' failed ({detail}); failing closed")
    return out.stdout


def _write_tree_files(tree: str, scratch: Path, cwd: Path | None) -> None:
    """Every regular file of *tree* under ``_TREE_PATHS``, written below *scratch*.

    Blobs are read with ``ls-tree`` and ``cat-file``, never ``git archive``: the tree's
    own ``.gitattributes`` (``export-ignore``, ``export-subst``) must not hide or
    rewrite a file that lands.
    """
    listing = _git_bytes("ls-tree", "-r", "-z", "--full-tree", tree, "--", *_TREE_PATHS, cwd=cwd)
    entries = []
    for record in filter(None, listing.split(b"\0")):
        meta, _, path = record.partition(b"\t")
        mode, kind, sha = meta.split()
        name = path.decode("utf-8", "replace")
        # Closed world: a link, gitlink or other mode is never followed or skipped.
        if kind != b"blob" or mode not in _REGULAR_FILE_MODES:
            raise SystemExit(
                f"[x] H4: tree {tree} holds {name} as {kind.decode()} {mode.decode()}, "
                "not a regular file; failing closed"
            )
        entries.append((path.decode("utf-8"), sha))
    request = b"".join(sha + b"\n" for _, sha in entries)
    output = _git_bytes("cat-file", "--batch", cwd=cwd, stdin=request) if entries else b""
    root = scratch.resolve()
    offset = 0
    for path, sha in entries:
        header_end = output.index(b"\n", offset)
        header = output[offset:header_end].split()
        if len(header) != 3 or header[0] != sha or header[1] != b"blob":
            raise SystemExit(f"[x] H4: could not read {path} in tree {tree}; failing closed")
        start = header_end + 1
        offset = start + int(header[2]) + 1
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise SystemExit(
                f"[x] H4: tree {tree} names a path outside it ({path}); failing closed"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(output[start : offset - 1])


def tree_cells(tree: str, cwd: Path | None = None) -> dict[str, str]:
    """The strict known cells of *tree* (a tree or commit), read as data.

    No checkout and no code from *tree* runs: its ``tests/`` blobs are written to
    scratch space and this checkout's (trusted) ``tree_known_cells`` parses them, so a
    lander holding credentials can judge a tree that has not landed (``--merge <main>
    <head>`` computes it and refuses a conflicted merge).
    """
    _git("cat-file", "-e", f"{tree}^{{tree}}", cwd=cwd)
    with tempfile.TemporaryDirectory(prefix="apm-h4-tree-") as scratch:
        _write_tree_files(tree, Path(scratch), cwd)
        try:
            return tree_known_cells(Path(scratch))
        except (OSError, ValueError, KeyError, SyntaxError, yaml.YAMLError) as exc:
            raise SystemExit(
                f"[x] H4: could not read the known cells of {tree} ({exc}); failing closed"
            ) from exc


def merged_tree(base: str, head: str, cwd: Path | None = None) -> str:
    """The tree ``git merge-tree --write-tree <base> <head>`` writes, only for a clean merge.

    merge-tree prints a tree id on a conflict too (exit 1); a conflicted tree is not
    what would land, so it fails closed instead of being judged.
    """
    out = subprocess.run(
        ["git", "merge-tree", "--write-tree", base, head],
        cwd=cwd,
        env=_tokenless_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode == 1:
        raise SystemExit(
            f"[x] H4: {head} does not merge cleanly onto {base}; resolve the conflict "
            "(merge the base into the PR) first. Failing closed"
        )
    if out.returncode != 0 or not out.stdout.strip():
        detail = (out.stderr.strip().splitlines() or [""])[-1]
        raise SystemExit(f"[x] H4: git merge-tree failed ({detail}); failing closed")
    return out.stdout.splitlines()[0].strip()


def judge_prs(
    prs: Iterable[int],
    cells: Callable[[], dict[str, str]] | None = None,
    transport: Transport = _gh_graphql,
) -> int:
    """The H4 verdict for the tree that lands *prs*: one query per PR, none without one."""
    closing: set[int] = set()
    texts: list[str] = []
    for pr in sorted(set(prs)):
        found, pr_texts = pull_request_closings(pr, transport)
        closing |= found
        texts += pr_texts
    return report(texts, closing, cells)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.quality.known_cell_closing")
    parser.add_argument("texts", nargs="*", help="Markdown files (PR body); stdin if none")
    parser.add_argument("--commits", help="commit messages, one JSON string per line")
    parser.add_argument("--commit-count", type=int, help="the PR's commit count")
    parser.add_argument("--head-sha", help="read the PR's commits from git: its head commit")
    parser.add_argument("--base-tip", help="with --head-sha: the freshly fetched base tip")
    merged = parser.add_argument_group("the merged tree (merge queue, train, main push, lander)")
    merged.add_argument("--pr", type=int, action="append", help="judge the tree for this PR")
    merged.add_argument("--queue-ref", help="a merge-queue ref: judge the PR it carries")
    merged.add_argument("--range", help="BASE..HEAD: judge the PRs a train or push lands")
    merged.add_argument("--tree", help="judge this tree or commit (no checkout)")
    merged.add_argument(
        "--merge",
        nargs=2,
        metavar=("BASE", "HEAD"),
        help="judge the clean merge of HEAD onto BASE (git merge-tree; a conflict fails)",
    )
    args = parser.parse_args(argv)
    if args.pr or args.queue_ref or args.range:
        if args.texts or args.commits is not None or args.head_sha is not None:
            parser.error("--pr, --queue-ref and --range read the PR from GitHub, not files")
        # Additive: a merge group's tree also lands the PRs queued ahead of its own.
        prs = list(args.pr or [])
        if args.queue_ref:
            prs.append(pr_from_queue_ref(args.queue_ref))
        if args.range:
            base, sep, head = args.range.partition("..")
            if not (sep and base and head):
                parser.error("--range takes BASE..HEAD")
            prs += prs_in_range(base, head)
        if args.tree and args.merge:
            parser.error("--tree and --merge are alternatives")
        tree = merged_tree(*args.merge) if args.merge else args.tree
        cells = (lambda: tree_cells(tree)) if tree else None
        return judge_prs(prs, cells)
    if args.tree or args.merge:
        parser.error("--tree and --merge go with --pr, --queue-ref or --range")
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
