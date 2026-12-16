"""Lander compose check: an admin landing is judged on the tree that would land.

Real-git cells: a temp repository whose main holds a tiny quality gate layout. Two
PRs that are green alone (one adds the gate, one adds a row the gate rejects) must
be refused on whichever lands second, as #6786 and #6766 composed red on main.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from scripts import lander_compose_check as lander

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

GATE = lander.Step(
    "quality",
    (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "checks"),
)
ROW_GATE = """\
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_row_is_in_the_baseline():
    listed = set((ROOT / "baseline.txt").read_text().split())
    assert {p.name for p in (ROOT / "rows").iterdir()} <= listed
"""


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose main has rows/r1.txt, its baseline, and a trivially green checks/."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(
        root,
        "base",
        {
            "rows/r1.txt": "1\n",
            "baseline.txt": "r1.txt\n",
            "checks/test_ok.py": "def test_ok():\n    pass\n",
            "README.md": "base\n",
        },
    )
    return root


def _commit(repo: Path, message: str, files: Mapping[str, str]) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _pr(repo: Path, name: str, files: Mapping[str, str]) -> str:
    """A PR branch off main's current tip; leaves main checked out."""
    _git(repo, "checkout", "-q", "-b", name, "main")
    sha = _commit(repo, name, files)
    _git(repo, "checkout", "-q", "main")
    return sha


def _land(repo: Path, branch: str) -> str:
    _git(repo, "merge", "-q", "--no-ff", "-m", f"land {branch}", branch)
    return _git(repo, "rev-parse", "HEAD")


def _check(repo: Path, head: str, **kwargs: object) -> lander.Result:
    kwargs.setdefault("steps", [GATE])
    kwargs.setdefault("main_green", True)
    return lander.check(repo, "main", head, scratch_dir=repo.parent, **kwargs)


def _worktrees(repo: Path) -> int:
    return _git(repo, "worktree", "list", "--porcelain").count("worktree ")


@pytest.mark.parametrize("first", ["gate", "row"])
def test_the_second_of_two_composing_landings_is_refused_in_either_order(
    repo: Path, first: str
) -> None:
    heads = {
        "gate": _pr(repo, "gate", {"checks/test_gate.py": ROW_GATE}),
        "row": _pr(repo, "row", {"rows/r2.txt": "2\n"}),
    }
    alone = {name: _check(repo, head) for name, head in heads.items()}
    assert {name: r.exit_code for name, r in alone.items()} == {"gate": 0, "row": 0}

    main = _land(repo, first)
    second = "row" if first == "gate" else "gate"
    refused = _check(repo, heads[second])

    assert refused.exit_code == 1
    assert refused.rcs["quality"] == 1
    assert refused.summary(7) == (
        f"compose #7 main={main[:8]} head={heads[second][:8]} tree={refused.tree[:8]} "
        f"quality=1 wall={refused.wall:.1f}s"
    )
    assert _worktrees(repo) == 1  # the temporary composed worktree is gone


def test_two_independent_landings_both_land(repo: Path) -> None:
    docs = _pr(repo, "docs", {"docs/c.md": "c\n"})
    notes = _pr(repo, "notes", {"notes/d.md": "d\n"})

    assert _check(repo, docs).exit_code == 0
    _land(repo, "docs")
    landed = _check(repo, notes)

    assert landed.exit_code == 0
    assert landed.rcs == {"quality": 0}


def test_a_landing_that_conflicts_with_main_is_refused(repo: Path) -> None:
    ours = _pr(repo, "ours", {"README.md": "ours\n"})
    theirs = _pr(repo, "theirs", {"README.md": "theirs\n"})
    assert _check(repo, ours).exit_code == 0
    _land(repo, "ours")

    def must_not_run(*_: object) -> int:
        raise AssertionError("a conflicted tree is never judged")

    result = _check(repo, theirs, runner=must_not_run)

    assert result.conflict is True
    assert result.exit_code == 1
    assert result.summary(9).endswith(f"conflict wall={result.wall:.1f}s")
    assert _worktrees(repo) == 1


@pytest.mark.parametrize(
    ("paths", "affected"),
    [
        (["docs/x.md"], False),
        (["tests/unit/test_x.py", "CHANGELOG.md"], False),
        ([], False),
        (["src/apm_cli/x.py"], True),
        (["docs/x.md", ".apm/architecture/contracts.json"], True),
        (["scripts/architecture_linter/rules.py"], True),
        (["scripts/lint_architecture_boundaries.py"], True),
        (["tests/fixtures/architecture_inventory/a.json"], True),
    ],
)
def test_only_an_architecture_input_requires_the_arch_linter(
    paths: list[str], affected: bool
) -> None:
    assert lander.arch_affected(paths) is affected


@pytest.mark.parametrize(("load5", "workers"), [(0.5, 4), (8.0, 4), (8.01, 1), (30.0, 1)])
def test_the_arch_linter_uses_four_workers_only_on_a_quiet_host(load5: float, workers: int) -> None:
    assert lander.arch_workers(load5) == workers


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str]]] = []

    def __call__(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        self.calls.append((argv[-1], dict(env)))
        assert (cwd / ".git").is_file()  # a real, detached git worktree
        return 0


STUBBED = [lander.Step("quality", ("run", "quality")), lander.Step("arch", ("run", "arch"))]


@pytest.mark.parametrize(
    ("files", "main_green", "ran"),
    [
        ({"docs/x.md": "x\n"}, True, ["quality"]),
        ({"docs/x.md": "x\n"}, False, ["quality", "arch"]),
        ({"src/apm_cli/x.py": "x = 1\n"}, True, ["quality", "arch"]),
    ],
)
def test_the_arch_linter_is_skipped_only_for_an_untouched_input_on_a_green_main(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    files: dict[str, str],
    main_green: bool,
    ran: list[str],
) -> None:
    head = _pr(repo, "pr", files)
    recorder = _Recorder()
    asked: list[str] = []

    def green(sha: str) -> bool:
        asked.append(sha)
        return main_green

    result = _check(repo, head, steps=STUBBED, runner=recorder, main_green=green)

    assert [name for name, _ in recorder.calls] == ran
    assert result.ran == ran
    assert result.rcs == {"quality": 0, "arch": 0}
    assert result.exit_code == 0
    skipped = lander.ARCH_SKIPPED in capsys.readouterr().out.splitlines()
    assert skipped is (ran == ["quality"])
    assert asked == ([] if "src/apm_cli/x.py" in files else [_git(repo, "rev-parse", "main")])


def test_the_pr_code_never_sees_lander_credentials(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "NPM_TOKEN", "ADO_APM_PAT", "AWS_SECRET"):
        monkeypatch.setenv(name, "secret")
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    recorder = _Recorder()

    _check(repo, head, steps=STUBBED[:1], runner=recorder)

    ((_, env),) = recorder.calls
    assert "secret" not in env.values()
    tree = Path(env["PYTHONPATH"].split(os.pathsep)[1])
    assert env["PYTHONPATH"].split(os.pathsep) == [str(tree / "src"), str(tree)]
    assert env["PATH"] == os.environ["PATH"]


def _api(runs: list[int], jobs: dict[int, list[tuple[str, str | None]]]):
    def fetch(path: str) -> object:
        if "/jobs" not in path:
            return {"workflow_runs": [{"id": run} for run in runs]}
        run = int(path.split("/runs/")[1].split("/")[0])
        return {"jobs": [{"name": n, "conclusion": c} for n, c in jobs[run]]}

    return fetch


def _unreachable(path: str) -> object:
    raise lander.Undecidable(f"gh api {path} failed")


@pytest.mark.parametrize(
    ("fetch", "green"),
    [
        (_api([1, 2], {1: [("Build", "failure")], 2: [("tier1 / Lint", "success")]}), True),
        (_api([2], {2: [("tier1 / Lint", "failure")]}), False),
        (_api([2], {2: [("tier1 / Lint", None)]}), False),
        (_api([1], {1: [("Lint", "success")]}), False),
        (_api([], {}), False),
        (_unreachable, False),
    ],
)
def test_main_is_arch_green_only_when_its_lint_job_succeeded(fetch, green: bool) -> None:
    assert lander.main_arch_green("abc123", fetch=fetch) is green
