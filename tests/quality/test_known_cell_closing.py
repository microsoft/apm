"""Rule H4 gate: a PR closing an issue a strict known cell cites must flip the cell (#4565)."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path

import pytest

from tests.quality import known_cell_closing
from tests.quality.known_cell_closing import cells_closed_by, closed_issues, commit_messages
from tests.quality.known_cell_issues import ROOT, known_cells, tree_known_cells

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]

_CELLS = {
    "machine:install.fresh": "#4703",
    "source:tests/unit/test_x.py:12": "#4742",
}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Fixes #4703", {4703}),
        ("closes #1, resolved #2 and FIXED: #3", {1, 2, 3}),
        ("Close #7\nfix #8\nresolve #9\nCLOSED #10\nResolves #11", {7, 8, 9, 10, 11}),
        ("Fixes microsoft/apm#4703 and fixes Microsoft/APM#5", {4703, 5}),
        ("Refs #4703; see #4742; related to #1", set()),
        ("Fixes other/repo#4703; hotfix #4742; prefixes #3", set()),
        ("<!-- Fixes #4703 -->\n```\nfixes #4742\n```\n`closes #1`", set()),
        ("``closes #1 ` x``\n\n~~~~\nfixes #2\n~~~~\n\n    resolves #3\n", set()),
        ("**Fixes** #4 and [fixes #5](https://example.com)", {4, 5}),
        ("Fi`example`xes #4703; fix `x` #4742; Fi<b>xes</b> #1", set()),
        ("Issue: Fixes #N | Refs #N", set()),
    ],
)
def test_closed_issues_reads_closing_keywords_only(body: str, expected: set[int]) -> None:
    assert closed_issues(body) == expected


def test_cells_closed_by_names_only_cells_citing_a_closed_issue() -> None:
    assert cells_closed_by({4703, 1}, _CELLS) == {"machine:install.fresh": "#4703"}
    assert cells_closed_by({1}, _CELLS) == {}


@pytest.fixture
def report(monkeypatch):
    monkeypatch.setattr(known_cell_closing, "known_cells", lambda: dict(_CELLS))
    return known_cell_closing.report


def test_pr_closing_a_cited_issue_fails_naming_the_cell(report, capsys) -> None:
    assert report(["Fixes #4742\nRefs #4703"]) == 1
    out = capsys.readouterr().out
    assert "source:tests/unit/test_x.py:12 -> #4742" in out
    assert "machine:install.fresh" not in out
    assert "python -m tests.quality.known_cell_issues --write" in out


def test_pr_closing_an_uncited_issue_passes(report, capsys) -> None:
    assert report(["Fixes #99\nRefs #4703"]) == 0
    assert capsys.readouterr().out.startswith("[+] H4")


def test_commit_message_closing_a_cited_issue_fails_despite_refs_body(report, capsys) -> None:
    assert report(["Refs #4703", "fix: route files\n\nFixes #4703\n"]) == 1
    assert "machine:install.fresh -> #4703" in capsys.readouterr().out


def test_gate_reads_the_body_from_stdin(monkeypatch, capsys) -> None:
    monkeypatch.setattr(known_cell_closing, "known_cells", lambda: dict(_CELLS))
    monkeypatch.setattr("sys.stdin", io.StringIO("closes microsoft/apm#4703"))
    assert known_cell_closing.main([]) == 1
    assert "machine:install.fresh -> #4703" in capsys.readouterr().out


def test_each_commit_message_is_scanned_on_its_own(report, capsys) -> None:
    assert report(["Refs #1", "chore: fix", "#4703 document the repro"]) == 0
    assert capsys.readouterr().out.startswith("[+] H4")


def test_truncated_commit_list_fails_closed() -> None:
    jsonl = '"chore: one"\n"fix: two\\n\\nFixes #1"\n'
    with pytest.raises(SystemExit, match="read 2 of the PR's 3 commit messages"):
        commit_messages(jsonl, 3)
    assert commit_messages(jsonl, 2) == ["chore: one", "fix: two\n\nFixes #1"]


# -- #5682: the PR's commits come from git, base tip..head, never capped --


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo, *args: str, stdin: bytes | None = None) -> str:
    env = {**os.environ, **_GIT_ENV, "GIT_CONFIG_GLOBAL": str(Path(repo).parent / "gitconfig")}
    return (
        subprocess.run(
            ["git", *args], cwd=repo, env=env, input=stdin, capture_output=True, check=True
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _commits(repo, messages: list[str]) -> str:
    """Append one commit per message on the current branch (one fast-import); return the head."""
    branch = _git(repo, "symbolic-ref", "HEAD")
    parent = (
        subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        .stdout.decode()
        .strip()
    )
    stream = bytearray()
    for n, message in enumerate(messages):
        body = message.encode("utf-8")
        stream += f"commit {branch}\ncommitter t <t@example.com> {1700000000 + n} +0000\n".encode()
        stream += f"data {len(body)}\n".encode() + body + b"\n"
        if n == 0 and parent:
            stream += f"from {parent}\n".encode()
    _git(repo, "fast-import", "--quiet", stdin=bytes(stream))
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def pr_repo(tmp_path):
    """A main branch with one commit and a PR branch cut from it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "gitconfig").write_text("", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    base = _commits(repo, ["chore: base"])
    _git(repo, "checkout", "-q", "-b", "pr")
    return repo, base


def _many(count: int, citing_at: int | None = None) -> list[str]:
    return [
        f"fix: step {n}\n\nFixes #4703\n" if n == citing_at else f"chore: step {n}"
        for n in range(1, count + 1)
    ]


def test_more_than_250_commits_are_read_in_full(pr_repo) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    head = _commits(repo, _many(260))
    messages = git_commit_messages(head, base, reported=260, cwd=repo)
    assert len(messages) == 260
    assert sum("chore: step 260" in m for m in messages) == 1


def test_only_the_251st_commit_citing_a_cell_still_blocks(pr_repo, report, capsys) -> None:
    """Negative control: the one citing commit sits past the API's 250 cap; H4 sees it."""
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    head = _commits(repo, _many(260, citing_at=251))
    assert report(["Refs #4703", *git_commit_messages(head, base, 260, cwd=repo)]) == 1
    assert "machine:install.fresh -> #4703" in capsys.readouterr().out


def test_a_range_without_the_citation_passes_as_today(pr_repo, report, capsys) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    head = _commits(repo, _many(260))
    assert report(["Refs #4703", *git_commit_messages(head, base, 260, cwd=repo)]) == 0
    assert capsys.readouterr().out.startswith("[+] H4")


def test_a_pr_that_merged_main_reads_only_its_own_commits(pr_repo, report) -> None:
    """base tip..head with the fresh base tip: main's own commits are not the PR's."""
    from tests.quality.known_cell_closing import git_commit_messages

    repo, _base = pr_repo
    _commits(repo, ["feat: pr work"])
    _git(repo, "checkout", "-q", "main")
    tip = _commits(repo, ["fix: on main\n\nFixes #4703\n"])
    _git(repo, "checkout", "-q", "pr")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge main into pr", "main")
    head = _git(repo, "rev-parse", "HEAD")
    messages = git_commit_messages(head, tip, reported=2, cwd=repo)
    assert len(messages) == 2  # the PR commit and the merge commit, not main's
    assert report(messages) == 0


def test_a_shallow_checkout_fails_closed(pr_repo, tmp_path) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, _base = pr_repo
    head = _commits(repo, _many(3))
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "pr", repo.as_uri(), str(shallow))
    with pytest.raises(SystemExit, match="checkout is shallow"):
        git_commit_messages(head, "HEAD", cwd=shallow)


def test_an_unresolvable_head_fails_closed(pr_repo) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    with pytest.raises(SystemExit, match="cat-file -e"):
        git_commit_messages("f" * 40, base, cwd=repo)


def test_a_range_without_a_merge_base_fails_closed(pr_repo) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, _base = pr_repo
    head = _commits(repo, ["chore: pr"])
    _git(repo, "checkout", "-q", "--orphan", "unrelated")
    unrelated = _commits(repo, ["chore: unrelated root"])
    with pytest.raises(SystemExit, match="merge-base"):
        git_commit_messages(head, unrelated, cwd=repo)


def test_an_empty_range_fails_closed(pr_repo) -> None:
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    with pytest.raises(SystemExit, match="git counts 0 commits"):
        git_commit_messages(base, base, cwd=repo)


def test_a_count_the_messages_disagree_with_fails_closed(pr_repo, monkeypatch) -> None:
    from tests.quality import known_cell_closing as h4

    repo, base = pr_repo
    head = _commits(repo, _many(3))
    real = h4._git

    def truncated(*args: str, cwd=None) -> str:
        out = real(*args, cwd=cwd)
        return out.split("\0", 1)[1] if args[0] == "log" else out

    monkeypatch.setattr(h4, "_git", truncated)
    with pytest.raises(SystemExit, match="read 2 commit messages but git counts 3"):
        h4.git_commit_messages(head, base, cwd=repo)


@pytest.mark.parametrize("reported", [4, 271])
def test_a_reported_count_that_disagrees_fails_closed(pr_repo, reported: int) -> None:
    """The event's count is never capped (only the API list is), so any mismatch fails
    closed with the rerun-after-base-sync remedy, above 250 too (#5683 review)."""
    from tests.quality.known_cell_closing import git_commit_messages

    repo, base = pr_repo
    head = _commits(repo, _many(3))
    with pytest.raises(SystemExit, match="after syncing the PR with its base"):
        git_commit_messages(head, base, reported=reported, cwd=repo)


def test_a_criss_cross_history_reads_only_the_prs_own_commits(pr_repo, report) -> None:
    """Two merge-bases (main and the PR merged each other): base tip..head never counts
    main's commits, whichever merge-base git would pick (#5683 review)."""
    from tests.quality.known_cell_closing import git_commit_messages

    repo, _base = pr_repo
    p1 = _commits(repo, ["feat: p1"])
    _git(repo, "checkout", "-q", "main")
    m1 = _commits(repo, ["fix: m1 on main\n\nFixes #4703\n"])
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge p1 into main", p1)
    _git(repo, "checkout", "-q", "pr")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge m1 into pr", m1)
    _git(repo, "checkout", "-q", "main")
    tip = _commits(repo, ["chore: m2"])
    _git(repo, "checkout", "-q", "pr")
    head = _commits(repo, ["feat: p2"])
    assert sorted(_git(repo, "merge-base", "--all", tip, head).split()) == sorted([p1, m1])

    messages = git_commit_messages(head, tip, reported=2, cwd=repo)

    assert [m.splitlines()[0] for m in messages] == ["feat: p2", "Merge m1 into pr"]
    assert report(messages) == 0


def test_a_base_that_advanced_past_pr_commits_names_the_rerun_remedy(pr_repo) -> None:
    """Main merged one of the PR's commits after the event was sent: git counts fewer
    commits than the event reports. H4 fails closed and says this is a count mismatch to
    rerun after a base sync, never a known-cell finding (#5683 AUD)."""
    from tests.quality.known_cell_closing import git_commit_messages

    repo, _base = pr_repo
    first = _commits(repo, ["feat: p1"])
    head = _commits(repo, ["feat: p2"])
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--ff-only", first)
    tip = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(SystemExit) as stopped:
        git_commit_messages(head, tip, reported=2, cwd=repo)

    message = str(stopped.value)
    assert "git counts 1 commits in this PR but the pull request reports 2" in message
    assert "not a known-cell finding" in message
    assert "rerun the job after syncing the PR with its base" in message


# -- the merged tree (#6750): judge the tree that lands, not the PR head --------


def _pull_request(closing=(), body="", messages=(), repo="microsoft/apm", after=None) -> dict:
    nodes = [{"commit": {"message": m}} for m in messages]
    page = {"hasNextPage": after is not None, "endCursor": after}
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "body": body,
                    "closingIssuesReferences": {
                        "nodes": [
                            {"number": n, "repository": {"nameWithOwner": repo}} for n in closing
                        ]
                    },
                    "commits": {
                        "pageInfo": page,
                        "nodes": nodes,
                    },
                }
            }
        }
    }


def test_a_pr_whose_merged_tree_still_cites_its_closed_issue_fails(capsys) -> None:
    """#6750: its head cited nothing, the main it landed on did; the landed tree is judged."""
    queries: list[str] = []

    def transport(query: str) -> dict:
        queries.append(query)
        return _pull_request(closing=[4742], body="Refs #1")

    verdict = known_cell_closing.judge_prs([6750], lambda: dict(_CELLS), transport)

    out = capsys.readouterr().out
    assert verdict == 1
    assert (
        "[x] This PR closes #4742, but known cells still cite it: "
        "source:tests/unit/test_x.py:12. Flip them in this PR." in out
    )
    assert "pullRequest(number: 6750)" in queries[0]
    assert len(queries) == 1


def test_a_pr_without_closing_issues_passes_on_its_one_query(capsys) -> None:
    queries: list[str] = []

    def transport(query: str) -> dict:
        queries.append(query)
        return _pull_request(body="Refs #4742", messages=["chore: tidy"])

    assert known_cell_closing.judge_prs([6758], lambda: dict(_CELLS), transport) == 0
    assert capsys.readouterr().out.startswith("[+] H4")
    assert len(queries) == 1


def test_closing_references_union_the_keywords_of_the_body_and_commits(capsys) -> None:
    """GitHub's links (UI-linked issues too) and every closing keyword count; other repos do not."""
    reply = _pull_request(closing=[99], body="Fixes #4703", messages=["fix: x\n\nCloses #4742"])
    reply["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"].append(
        {"number": 4742, "repository": {"nameWithOwner": "other/repo"}}
    )

    closing, texts = known_cell_closing.pull_request_closings(1, lambda _q: reply)

    assert closing == {99}
    assert set().union(*map(closed_issues, texts)) == {4703, 4742}
    assert known_cell_closing.report(texts, closing, lambda: dict(_CELLS)) == 1
    assert "#4703, but known cells still cite it: machine:install.fresh" in capsys.readouterr().out


@pytest.mark.parametrize(
    "reply",
    [
        {"errors": [{"message": "Bad credentials"}]},
        {"data": {"repository": {"pullRequest": None}}},
    ],
    ids=["graphql-error", "no-pull-request"],
)
def test_an_unreadable_pull_request_fails_closed(reply: dict) -> None:
    with pytest.raises(SystemExit, match=r"(?i)failing closed"):
        known_cell_closing.pull_request_closings(6750, lambda _q: reply)


def test_a_pr_with_more_than_100_commits_is_read_page_by_page() -> None:
    """GitHub pages a connection at 100 nodes: every page is read, none is cut."""
    queries: list[str] = []

    def transport(query: str) -> dict:
        queries.append(query)
        if 'after: "c1"' in query:
            return _pull_request(messages=["fix: late\n\nFixes #4703"])
        return _pull_request(messages=[f"chore: {i}" for i in range(100)], after="c1")

    closing, texts = known_cell_closing.pull_request_closings(6750, transport)
    assert closing == set()

    assert len(texts) == 102
    assert set().union(*map(closed_issues, texts)) == {4703}
    assert [("first: 100" in q, 'after: "c1"' in q) for q in queries] == [
        (True, False),
        (True, True),
    ]


def test_a_merge_queue_ref_names_its_pr() -> None:
    assert (
        known_cell_closing.pr_from_queue_ref("gh-readonly-queue/main/pr-6750-3f5d2814b78f") == 6750
    )
    assert (
        known_cell_closing.pr_from_queue_ref("refs/heads/gh-readonly-queue/main/pr-7-abcdef0") == 7
    )
    with pytest.raises(SystemExit, match=r"not a merge-queue ref"):
        known_cell_closing.pr_from_queue_ref("queue/t0001/p1-full")


def test_a_range_names_the_prs_a_train_or_push_lands(monkeypatch) -> None:
    log = "\0".join(
        [
            "Merge #6750: fix(mcp): runnable remedy\n",
            "test: x\n\nApm-Train: t0007 k=2 pr=#6753 head=abc base=def\nQueue-Base: def\n",
            "Merge pull request #6760 from owner/branch\n\nTitle\n",
            "docs: unrelated\n\nRefs #12\n",
            "",
        ]
    )
    calls: list[tuple] = []
    monkeypatch.setattr(known_cell_closing, "_git", lambda *a, **_k: calls.append(a) or log)

    assert known_cell_closing.prs_in_range("b", "h") == [6750, 6753, 6760]
    assert calls == [("log", "--first-parent", "-z", "--format=%B", "b..h")]


def test_the_cli_judges_a_given_tree_for_a_queued_pr(monkeypatch, capsys) -> None:
    seen: dict[str, object] = {}

    def judge(prs, cells, transport=None):
        seen["prs"], seen["cells"] = list(prs), cells() if cells else None
        return 1

    monkeypatch.setattr(known_cell_closing, "judge_prs", judge)
    monkeypatch.setattr(known_cell_closing, "tree_cells", lambda tree: {"tree": tree})

    assert (
        known_cell_closing.main(
            ["--queue-ref", "gh-readonly-queue/main/pr-6750-3f5d2814", "--tree", "f3434b28"]
        )
        == 1
    )
    assert seen == {"prs": [6750], "cells": {"tree": "f3434b28"}}
    with pytest.raises(SystemExit):
        known_cell_closing.main(["--tree", "f3434b28"])
    monkeypatch.setattr(known_cell_closing, "prs_in_range", lambda base, head: [6741])
    queued = ["--queue-ref", "gh-readonly-queue/main/pr-6750-3f5d2814", "--range", "b..h"]
    assert known_cell_closing.main(queued) == 1
    assert seen["prs"] == [6750, 6741], "a merge group lands the PRs queued ahead of its own"
    capsys.readouterr()


def test_the_lander_judges_only_a_clean_merge(tmp_path: Path) -> None:
    """merge-tree prints a tree id on a conflict too (exit 1): that tree never lands."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tmp_path)]

    def commit(branch: str, start: str, name: str, text: str) -> None:
        subprocess.run([*git, "checkout", "-q", "-B", branch, start], check=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
        subprocess.run([*git, "add", name], check=True)
        subprocess.run([*git, "commit", "-q", "-m", branch], check=True)

    subprocess.run([*git, "init", "-q", "-b", "base"], check=True)
    (tmp_path / "f.txt").write_text("base\n", encoding="utf-8")
    subprocess.run([*git, "add", "f.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    commit("main", "base", "f.txt", "main\n")
    commit("pr", "base", "f.txt", "pr\n")  # conflicts with main
    commit("clean", "base", "g.txt", "other\n")

    tree = known_cell_closing.merged_tree("main", "clean", cwd=tmp_path)

    listed = subprocess.run([*git, "ls-tree", tree], capture_output=True, text=True, check=True)
    assert [line.split()[-1] for line in listed.stdout.splitlines()] == ["f.txt", "g.txt"]
    with pytest.raises(SystemExit, match=r"does not merge cleanly onto main"):
        known_cell_closing.merged_tree("main", "pr", cwd=tmp_path)


# -- the lander reads a tree as data (#6777): no code from it runs ---------------

# Code a hostile tree carries where an importing loader would run it.
_HOSTILE = "import pathlib\npathlib.Path({marker!r}).write_text('ran')\nraise SystemExit('ran')\n"
_TREE_FILES = {
    "pyproject.toml": "[project]\nname = 'x'\n",
    "scripts/README.md": "x\n",
    "src/README.md": "x\n",
    "tests/quality/generated_obligations.json": '{"known_failing": {"J|J05|4|O11": "#4703"}}',
    "tests/lifecycle/journeys/consumer/J99-x.yaml": (
        "id: J99\nknown_cells:\n  - id: J99|1|O2\n    tracking: '#4703'\n"
    ),
    "tests/lifecycle/machines/test_m_x.py": (
        '_ISSUE = "#4703"\nKNOWN_CELLS = (KnownCell("x.fresh", "I1", _ISSUE, "m", None),)\n'
    ),
    "tests/lifecycle/generator/rules.py": "RULE_CELL_KNOWN = {'rule|U1|x': ('#4742', 'r')}\n",
    "tests/utils/lifecycle_evidence.py": (
        "KNOWN_OUTPUT_CELLS = (KnownOutputCell(id='o', law='I9', issue='#4742'),)\n"
    ),
    "tests/fixtures/lifecycle_bug_ledger.json": (
        '{"property_catalog": [{"id": "list.x", "forward": "#4742"}]}'
    ),
    "tests/unit/test_x.py": (
        "import pytest\n\n\n@pytest.mark.xfail(strict=True, reason='#4703 known')\n"
        "def test_x():\n    pass\n"
    ),
}


def _tree(repo: Path, files: dict[str, str]) -> str:
    """A commit of *files* in a fresh repository at *repo*; return its sha."""
    repo.mkdir()
    (repo.parent / "gitconfig").write_text("", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "tree")
    return _git(repo, "rev-parse", "HEAD")


def test_the_lander_judges_a_tree_as_data_and_runs_none_of_its_code(tmp_path, capsys) -> None:
    """A tree whose loader, conftest and sitecustomize write a marker and exit still has
    its known cells read (by this checkout's parser) and judged; none of its code ran."""
    marker = tmp_path / "ran"
    hostile = _HOSTILE.format(marker=str(marker))
    files = {
        **_TREE_FILES,
        "tests/quality/known_cell_issues.py": hostile,
        "tests/conftest.py": hostile,
        "tests/sitecustomize.py": hostile,
        "tests/__init__.py": hostile,
    }
    tree = _tree(tmp_path / "repo", files)

    cells = known_cell_closing.tree_cells(tree, cwd=tmp_path / "repo")
    verdict = known_cell_closing.judge_prs(
        [6750], lambda: cells, lambda query: _pull_request(closing=[4703])
    )

    out = capsys.readouterr().out
    assert not marker.exists()
    assert cells == {
        "generated:J|J05|4|O11": "#4703",
        "journey:J99:J99|1|O2": "#4703",
        "law:list.x": "#4742",
        "machine:x.fresh": "#4703",
        "output:o": "#4742",
        "rule:rule|U1|x": "#4742",
        "source:tests/lifecycle/machines/test_m_x.py:2": "#4703",
        "source:tests/unit/test_x.py:4": "#4703",
    }
    assert verdict == 1
    assert "[x] This PR closes #4703, but known cells still cite it: " in out


def test_a_tree_whose_known_cells_are_not_data_fails_closed(tmp_path) -> None:
    """Negative control: a KNOWN_CELLS only code could compute is not run, it fails H4."""
    files = {
        **_TREE_FILES,
        "tests/lifecycle/machines/test_m_x.py": "KNOWN_CELLS = tuple(make_cells())\n",
    }
    tree = _tree(tmp_path / "repo", files)

    with pytest.raises(SystemExit, match=r"could not read the known cells of .*failing closed"):
        known_cell_closing.tree_cells(tree, cwd=tmp_path / "repo")


def test_no_git_run_on_a_pr_tree_gets_the_landers_tokens(tmp_path, monkeypatch) -> None:
    """The lander holds GH_TOKEN and GITHUB_TOKEN; the git commands that read PR content
    (merge-tree, archive) run without them."""
    tree = _tree(tmp_path / "repo", _TREE_FILES)
    monkeypatch.setenv("GH_TOKEN", "lander-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "lander-secret")
    seen: list[tuple[str, dict]] = []
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] == "git":
            verb = next(a for a in argv[1:] if not a.startswith("-"))
            seen.append((verb, kwargs.get("env") or dict(os.environ)))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)

    merged = known_cell_closing.merged_tree(tree, tree, cwd=tmp_path / "repo")
    known_cell_closing.tree_cells(merged, cwd=tmp_path / "repo")

    assert {"merge-tree", "ls-tree", "cat-file"} <= {verb for verb, _ in seen}
    assert all("lander-secret" not in env.values() for _, env in seen)


def test_the_data_reader_lists_the_known_cells_the_loader_does() -> None:
    """The lander's data-only reader and the importing loader agree on this checkout."""
    assert tree_known_cells(ROOT) == known_cells()


def test_a_tree_cannot_hide_a_known_cell_with_export_ignore(tmp_path) -> None:
    """The tree's own .gitattributes does not decide what the lander reads: an
    export-ignored test still lands, so its strict xfail is still judged."""
    files = {**_TREE_FILES, ".gitattributes": "tests/unit/test_x.py export-ignore\n"}
    tree = _tree(tmp_path / "repo", files)

    cells = known_cell_closing.tree_cells(tree, cwd=tmp_path / "repo")

    assert cells["source:tests/unit/test_x.py:4"] == "#4703"


_EVIDENCE = "tests/utils/lifecycle_evidence.py"
_RULES = "tests/lifecycle/generator/rules.py"
_OTHER = "tests/unit/test_y.py"
_CELL = "KnownOutputCell(id='p', law='I9', issue='#4703')"
_RULE = "{'rule|U2|y': ('#4703', 'r')}"
# Closed world: each shape below could change a cell table at run time, so the data
# reader refuses it. A new shape is one line here.
_MUTATIONS = {
    "augmented": (_EVIDENCE, f"KNOWN_OUTPUT_CELLS += ({_CELL},)"),
    "rebound": (_EVIDENCE, f"KNOWN_OUTPUT_CELLS = (*KNOWN_OUTPUT_CELLS, {_CELL})"),
    "global-in-function": (
        _EVIDENCE,
        f"def _more():\n    global KNOWN_OUTPUT_CELLS\n    KNOWN_OUTPUT_CELLS = ({_CELL},)",
    ),
    "subscript-store": (_RULES, "RULE_CELL_KNOWN['rule|U2|y'] = ('#4703', 'r')"),
    "update": (_RULES, f"RULE_CELL_KNOWN.update({_RULE})"),
    "setdefault": (_RULES, "RULE_CELL_KNOWN.setdefault('rule|U2|y', ('#4703', 'r'))"),
    "del": (_RULES, "del RULE_CELL_KNOWN['rule|U1|x']"),
    "in-place-or": (_RULES, f"RULE_CELL_KNOWN |= {_RULE}"),
    "globals": (_RULES, f"globals()['RULE_CELL_KNOWN'] = {_RULE}"),
    "star-import": (_RULES, "from tests.lifecycle.generator.extra import *"),
    "nested-binding": (_RULES, f"if True:\n    RULE_CELL_KNOWN = {_RULE}"),
    "passed-to-a-call": (_RULES, "_register(RULE_CELL_KNOWN)"),
    "renamed-import": (
        _OTHER,
        "from tests.lifecycle.generator.rules import RULE_CELL_KNOWN as R\n"
        "R['rule|U2|y'] = ('#4703', 'r')",
    ),
    "module-attribute": (
        _OTHER,
        "from tests.lifecycle.generator import rules\n"
        "rules.RULE_CELL_KNOWN['rule|U2|y'] = ('#4703', 'r')",
    ),
    "setattr-by-name": (_OTHER, f"import rules\nsetattr(rules, 'RULE_CELL_KNOWN', {_RULE})"),
    "reverse-alias-rule": (
        _RULES,
        "from tests.lifecycle.generator.extra import ROWS as RULE_CELL_KNOWN",
    ),
    "reverse-alias-output": (_EVIDENCE, "from tests.utils.extra import ROWS as KNOWN_OUTPUT_CELLS"),
    "import-from-elsewhere": (_EVIDENCE, "from tests.utils.extra import KNOWN_OUTPUT_CELLS"),
    "relative-import-elsewhere": (_RULES, "from .extra import RULE_CELL_KNOWN"),
    "plain-import-as": (_RULES, "import tests.lifecycle.generator.extra as RULE_CELL_KNOWN"),
    "rebound-constant": ("tests/lifecycle/machines/test_m_x.py", "_ISSUE = '#99'"),
    "owner-star-import-only": ("tests/lifecycle/machines/test_m_star.py", "from cells import *"),
    "globals-update-keyword": (_RULES, f"globals().update(RULE_CELL_KNOWN={_RULE})"),
    "globals-update-dict": (_EVIDENCE, "globals().update({'KNOWN_OUTPUT_CELLS': ()})"),
    "exec-in-owner": (_RULES, "exec('RULE_CELL_KNOWN = {}')"),
    "machine-append": (
        "tests/lifecycle/machines/test_m_x.py",
        "KNOWN_CELLS.append(KnownCell('y', 'I1', '#4703', 'm', None))",
    ),
}


@pytest.mark.parametrize("shape", sorted(_MUTATIONS))
def test_a_cell_table_changed_outside_its_literal_binding_fails_closed(
    tmp_path, shape: str
) -> None:
    """Closed world: any reference to a cell table other than its one literal binding and
    the read-only uses is refused, so the reader never reads an initializer code changes."""
    path, line = _MUTATIONS[shape]
    files = {**_TREE_FILES, path: _TREE_FILES.get(path, "") + "\n" + line + "\n"}
    tree = _tree(tmp_path / "repo", files)

    with pytest.raises(SystemExit, match=r"could not read the known cells of .*failing closed"):
        known_cell_closing.tree_cells(tree, cwd=tmp_path / "repo")


def test_the_read_only_uses_of_a_cell_table_are_accepted(tmp_path) -> None:
    """Control: the shapes main uses (an import, a loop, a comprehension, .get, a tuple
    bound whole) leave the tree readable."""
    reads = (
        "from tests.utils.lifecycle_evidence import KNOWN_OUTPUT_CELLS\n"
        "from tests.lifecycle.generator.rules import RULE_CELL_KNOWN\n"
        "ids = [cell.id for cell in KNOWN_OUTPUT_CELLS]\n"
        "for cell in KNOWN_OUTPUT_CELLS if ids else ():\n    pass\n"
        "known = KNOWN_OUTPUT_CELLS\n"
        "rule = RULE_CELL_KNOWN.get('rule|U1|x')\n"
    )
    tree = _tree(tmp_path / "repo", {**_TREE_FILES, _OTHER: reads})

    cells = known_cell_closing.tree_cells(tree, cwd=tmp_path / "repo")

    assert cells["output:o"] == "#4742"
    assert cells["rule:rule|U1|x"] == "#4742"


def test_a_tree_entry_that_is_not_a_regular_file_fails_closed(tmp_path) -> None:
    """Closed world: a symbolic link under tests/ is neither followed nor skipped."""
    repo = tmp_path / "repo"
    _tree(repo, _TREE_FILES)
    (repo / "tests/unit/test_link.py").symlink_to("test_x.py")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "link")
    tree = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(SystemExit, match=r"holds tests/unit/test_link.py as blob 120000"):
        known_cell_closing.tree_cells(tree, cwd=repo)
