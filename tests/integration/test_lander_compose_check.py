"""Lander compose check: an admin landing is judged on the tree that would land.

Real-git cells: a temp repository whose main holds a tiny quality gate layout. Two
PRs that are green alone (one adds the gate, one adds a row the gate rejects) must
be refused on whichever lands second, as #6786 and #6766 composed red on main.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import lander_compose_check as lander

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-ci-validation-topology"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the lander runs on the POSIX release host only"
    ),
]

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


# A fake clock for commit dates: every commit or merge is one minute after the last.
_NOW = [0]
_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _now() -> str:
    return (_EPOCH + timedelta(minutes=_NOW[0])).strftime("%Y-%m-%dT%H:%M:%SZ")


PYPROJECT = """\
[project]
name = "apm-cli"
version = "{version}"

[project.scripts]
apm = "{apm}"
{extra}"""


def _git(repo: Path, *args: str) -> str:
    env = None
    if args[0] in ("commit", "merge"):
        _NOW[0] += 1
        env = {**os.environ, "GIT_AUTHOR_DATE": _now(), "GIT_COMMITTER_DATE": _now()}
    out = subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose main has rows/r1.txt, its baseline, and a trivially green checks/."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    _NOW[0] = 0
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
            "pyproject.toml": PYPROJECT.format(version="0.42.0", apm=lander.LAUNCHER[1], extra=""),
            **{script: "" for script in lander.RATCHET_SCRIPTS.values()},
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


# The tests inject a pass-through sandbox so gates run on any CI runner; the CLI
# never does (it detects an OS sandbox and fails closed without one).
PASS_THROUGH = lander.Sandbox("test pass-through", ())


def _check(repo: Path, head: str, **kwargs: object) -> lander.Result:
    kwargs.setdefault("steps", [GATE])
    kwargs.setdefault("sandbox", PASS_THROUGH)
    # The cited green run tested main as it is now, unless a cell says otherwise.
    kwargs.setdefault("ci_started", lambda sha: lander.CiRun(base=_git(repo, "rev-parse", "main")))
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


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str]]] = []

    def __call__(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        self.calls.append((argv[-1], dict(env)))
        assert (cwd / ".git").is_file()  # a real, detached git worktree
        return 0


STUBBED = [lander.Step("quality", ("run", "quality")), lander.Step("arch", ("run", "arch"))]


def test_the_arch_linter_runs_for_a_docs_only_landing(repo: Path) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    recorder = _Recorder()

    result = _check(repo, head, steps=STUBBED, runner=recorder)

    assert [name for name, _ in recorder.calls] == ["quality", "arch"]
    assert result.rcs == {"quality": 0, "arch": 0}
    assert result.exit_code == 0


# The gate reports what it can see of the lander's gh credentials.
PROBE = """\
import json, os
path = os.path.expanduser("~/.config/gh/hosts.yml")
seen = open(path).read() if os.path.exists(path) else None
print("PROBE " + json.dumps({"home": os.environ.get("HOME"), "path": path, "seen": seen}))
"""


def test_a_gate_cannot_read_the_landers_gh_credentials(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_home = tmp_path / "lander-home"
    planted = real_home / ".config" / "gh" / "hosts.yml"
    planted.parent.mkdir(parents=True)
    planted.write_text("github.com:\n    oauth_token: planted-secret\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.setenv("GH_TOKEN", "planted-secret")
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    probe = lander.Step("quality", (sys.executable, "-c", PROBE))

    result = _check(repo, head, steps=[probe], runner=lander.run_step)

    out = result.tails["quality"]
    assert result.exit_code == 0
    assert "planted-secret" not in out
    (line,) = [line for line in out.splitlines() if line.startswith("PROBE ")]
    seen = json.loads(line[len("PROBE ") :])
    assert seen["home"] != str(real_home)
    assert seen["path"] != str(planted)
    assert seen["seen"] is None
    assert not Path(seen["home"]).exists()  # the throwaway HOME is removed afterwards


def test_a_moved_file_reports_its_old_path(repo: Path) -> None:
    _commit(repo, "src module", {"src/apm_cli/x.py": "x = 1\n"})
    _git(repo, "checkout", "-q", "-b", "move", "main")
    (repo / "docs").mkdir()
    _git(repo, "mv", "src/apm_cli/x.py", "docs/x.py")
    _git(repo, "commit", "-q", "-m", "move")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")

    paths = lander.landing_paths(repo, _git(repo, "rev-parse", "main"), head)

    shown = subprocess.run(
        ["git", "show", "--no-renames", "--name-only", "--format=", head],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert shown.returncode == 0
    assert sorted(shown.stdout.split()) == ["docs/x.py", "src/apm_cli/x.py"]
    assert sorted(paths) == sorted(shown.stdout.split())


MODULE = "".join(f"v{i} = {i}\n" for i in range(12))


def _ruff_only(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
    """Run the plan's ruff step for real; every other gate passes."""
    if Path(argv[0]).name.startswith("ruff"):
        return lander.run_step(argv, cwd, env)
    return 0


def test_two_landings_that_compose_a_duplicate_def_are_refused(repo: Path) -> None:
    _commit(repo, "module", {"pkg/m.py": MODULE})
    top = _pr(repo, "top", {"pkg/m.py": "def f():\n    return 1\n\n\n" + MODULE})
    bottom = _pr(repo, "bottom", {"pkg/m.py": MODULE + "\n\ndef f():\n    return 2\n"})
    alone = {
        name: _check(repo, sha, steps=None, runner=_ruff_only)
        for name, sha in {"top": top, "bottom": bottom}.items()
    }
    assert {name: r.exit_code for name, r in alone.items()} == {"top": 0, "bottom": 0}
    _land(repo, "top")

    refused = _check(repo, bottom, steps=None, runner=_ruff_only)

    assert refused.exit_code == 1
    assert refused.rcs["ruff"] == 1


def test_the_gate_python_imports_the_composed_tree_without_pythonpath(tmp_path: Path) -> None:
    package = tmp_path / "tree" / "src" / "apm_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("WHERE = 'composed tree'\n", encoding="utf-8")
    manifest = PYPROJECT.format(version="0.42.0", apm=lander.LAUNCHER[1], extra="")
    (tmp_path / "tree" / "pyproject.toml").write_text(manifest, encoding="utf-8")
    python = lander.tree_python(tmp_path, tmp_path / "tree")
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}

    out = subprocess.run(
        [python, "-c", "import apm_cli, pytest; print(apm_cli.WHERE)"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "composed tree"


def _tested_now(repo: Path) -> object:
    """A green run that tested the PR on main as it is right now."""
    base = _git(repo, "rev-parse", "main")
    return lambda sha: lander.CiRun(base=base, run_id=7)


@pytest.mark.parametrize(
    ("moved", "exit_code"),
    [
        ({"tests/fixtures/lifecycle_bug_ledger/bugs/1.json": "{}\n"}, 4),
        ({"tests/quality/test_new_gate.py": "def test_x():\n    pass\n"}, 4),
        ({"docs/x.md": "theirs\n"}, 4),  # the PR's own file
        ({"docs/unrelated.md": "u\n"}, 0),
    ],
)
def test_main_moving_under_its_inputs_since_the_pr_ci_ran_needs_fresh_ci(
    repo: Path, moved: dict[str, str], exit_code: int
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    ci_started = _tested_now(repo)
    _pr(repo, "other", moved)
    _land(repo, "other")
    recorder = _Recorder()

    result = _check(repo, head, steps=STUBBED, runner=recorder, ci_started=ci_started)

    assert result.exit_code == exit_code
    assert bool(result.stale) is (exit_code == 4)
    assert bool(recorder.calls) is (exit_code == 0)  # a stale landing builds no tree
    if exit_code == 4:
        assert result.summary(5).startswith(f"compose #5 main={result.main[:8]}")
        assert f" {lander.FRESH_CI_NEEDED}: main moved since " in result.summary(5)


def test_a_head_without_a_green_ci_run_needs_fresh_ci(repo: Path) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    recorder = _Recorder()

    result = _check(repo, head, steps=STUBBED, runner=recorder, ci_started=lambda sha: None)

    assert result.exit_code == 4
    assert result.stale == f"no green CI pull_request run on {head[:8]}"
    assert recorder.calls == []


def test_the_real_plan_runs_the_registry_gates_and_only_the_quality_modules_touched(
    repo: Path,
) -> None:
    quality = {
        "tests/quality/helper.py": "VALUE = 1\n",
        "tests/quality/test_uses_helper.py": "from tests.quality import helper\n",
        "tests/quality/test_unrelated.py": "def test_u():\n    pass\n",
        "tests/quality/test_lifecycle_bug_ledger.py": "import helper\n",
    }
    _commit(repo, "quality layout", quality)
    head = _pr(repo, "pr", {"tests/quality/helper.py": "VALUE = 2\n"})
    calls: list[tuple[str, ...]] = []

    def runner(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        calls.append(tuple(argv[1:]))
        return 0

    result = _check(repo, head, steps=None, runner=runner)

    assert result.exit_code == 0
    main = _git(repo, "rev-parse", "main")
    assert result.rcs == {name: 0 for name in lander.STEP_NAMES}
    assert calls[:8] == [
        ("-m", "pytest", *lander.PYTEST_FLAGS, *lander.REGISTRY_GATES),
        ("-m", "tests.quality.taxonomy", "--changed", "--base-ref", main),
        ("scripts/check_ledger_modelling_baseline.py", "--base-ref", main),
        ("scripts/check_complexity_ratchet.py", "--base-ref", main),
        ("-m", "pytest", *lander.PYTEST_FLAGS, "tests/quality/test_uses_helper.py"),
        ("check", "--no-cache", "tests/quality/helper.py"),
        ("format", "--check", "--no-cache", "tests/quality/helper.py"),
        ("scripts/lint_architecture_boundaries.py", "--root", ".", "--workers", calls[7][-1]),
    ]
    assert len(calls) == 8  # no src/ change, so no pylint duplication run


def _runs_api(head: str, created_at: str, pull_requests: list[dict]):
    def fetch(path: str) -> object:
        run = {"id": 99, "name": "CI", "conclusion": "success", "head_sha": head}
        return {
            "workflow_runs": [{**run, "created_at": created_at, "pull_requests": pull_requests}]
        }

    return fetch


def _backdated_commit(repo: Path, files: Mapping[str, str], when: str) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "commit", "-q", "-m", "back-dated"], cwd=repo, env=env, check=True)


def test_a_backdated_main_commit_cannot_make_a_stale_run_count(repo: Path) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    tested = _git(repo, "rev-parse", "main")
    created_at = _now()
    # Lands after the run, dated before it: a timestamp rule would call it tested.
    _backdated_commit(
        repo, {"tests/fixtures/lifecycle_bug_ledger/bugs/1.json": "{}\n"}, "2026-01-01T00:00:00Z"
    )
    fetch = _runs_api(head, created_at, [{"base": {"sha": tested}}])
    recorder = _Recorder()

    result = _check(
        repo,
        head,
        steps=STUBBED,
        runner=recorder,
        ci_started=lambda sha: lander.green_ci_run(sha, fetch=fetch),
    )

    assert result.exit_code == 4
    assert result.stale.startswith(f"main moved since the tested base {tested[:8]} touching")
    assert recorder.calls == []


@pytest.mark.parametrize("pull_requests", [[], [{}], [{"base": {}}], [{"base": {"sha": ""}}]])
def test_a_green_run_without_a_tested_base_needs_fresh_ci(
    repo: Path, pull_requests: list[dict]
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    fetch = _runs_api(head, _now(), pull_requests)
    recorder = _Recorder()

    result = _check(
        repo,
        head,
        steps=STUBBED,
        runner=recorder,
        ci_started=lambda sha: lander.green_ci_run(sha, fetch=fetch),
    )

    assert result.exit_code == 4
    assert result.stale == "green CI run 99 recorded no tested base"
    assert recorder.calls == []


def test_the_cli_prints_the_main_and_head_it_composed(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    main = _git(repo, "rev-parse", "main")
    monkeypatch.setattr(lander, "wait_for_load", lambda: None)
    monkeypatch.setattr(lander, "green_ci_run", lambda sha: None)

    code = lander.main(["--main", main, "--head", head, "--repo-root", str(repo)])

    assert code == 4
    assert f"COMPOSED_MAIN={main} COMPOSED_HEAD={head}" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    "argv",
    [
        (sys.executable, "-c", "print('gate-started', flush=True); import time; time.sleep(30)"),
        (str(Path(os.devnull).parent / "no-such-apm-gate-tool"),),
    ],
    ids=["timeout", "tool-not-found"],
)
def test_a_gate_that_times_out_or_cannot_start_is_undecided(
    repo: Path, argv: tuple[str, ...]
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})

    result = _check(repo, head, steps=[lander.Step("quality", argv)], step_timeout=2)

    assert result.exit_code == 2
    assert result.undecided.startswith("quality: ")
    assert result.report().startswith("--- quality ")
    if "time.sleep" in argv[-1]:
        assert result.undecided == "quality: timed out after 2s"
        assert result.report().splitlines()[1:] == ["gate-started"]
    assert _worktrees(repo) == 1


def test_a_failing_gate_shows_its_output_tail(repo: Path) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    loud = (sys.executable, "-c", "print('boom-marker'); raise SystemExit(3)")

    result = _check(repo, head, steps=[lander.Step("quality", loud)])

    assert result.exit_code == 1
    assert result.rcs == {"quality": 3}
    assert "boom-marker" in result.report()


def test_a_planted_log_symlink_cannot_overwrite_a_host_file(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Red at 4853e99e: a symlink planted at the log path (in a gate-writable temp
    dir) made the unsandboxed lander write PR output into the host file."""
    host = tmp_path / "host-file.txt"
    host.write_text("original host content\n", encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "quality.log").symlink_to(host)
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    loud = (sys.executable, "-c", "print('PR-CONTROLLED OUTPUT')")

    result = _check(repo, head, steps=[lander.Step("quality", loud)], log_dir=logs)

    assert host.read_text(encoding="utf-8") == "original host content\n"
    assert result.exit_code == 2
    assert result.undecided.startswith(f"--log-dir {logs} is gate-writable")
    assert f"[x] {result.undecided}" in capsys.readouterr().out.splitlines()
    assert result.ran == []


FAKE_RUFF = """#!/bin/sh
echo planted ruff
touch "{marker}"
"""


def test_a_composed_tree_cannot_plant_the_ruff_a_gate_runs(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "planted-ruff-ran"
    _git(repo, "checkout", "-q", "-b", "pr", "main")
    # A relative PATH entry ("bin", ".") would resolve these against the composed tree.
    for name in ("bin/ruff", "ruff", "bin/git"):
        fake = repo / name
        fake.parent.mkdir(parents=True, exist_ok=True)
        fake.write_text(FAKE_RUFF.format(marker=marker), encoding="utf-8")
        fake.chmod(0o755)
    head = _commit(repo, "plant ruff", {"pkg/m.py": "x = 1\n"})
    _git(repo, "checkout", "-q", "main")
    monkeypatch.setenv("PATH", os.pathsep.join(["bin", ".", os.environ["PATH"]]))
    call = "import subprocess; [subprocess.run([t, '--version']) for t in ('ruff', 'git')]"
    by_name = lander.Step("ratchet", (sys.executable, "-c", call))

    planned = _check(repo, head, steps=None, runner=_ruff_only)
    named = _check(repo, head, steps=[by_name])

    assert planned.exit_code == 0
    assert {"ruff", "format"} <= set(planned.ran)
    assert named.exit_code == 0
    assert named.tails["ratchet"].startswith("ruff 0.15.")
    assert "git version" in named.tails["ratchet"]
    assert not marker.exists()


def test_a_lander_ruff_that_is_not_the_pin_is_undecided(tmp_path: Path) -> None:
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    ruff = venv_bin / "ruff"
    ruff.write_text("#!/bin/sh\necho ruff 0.14.9\n", encoding="utf-8")
    ruff.chmod(0o755)

    with pytest.raises(lander.Undecidable, match=r"not the uv\.lock pin ruff 0\.15\.x"):
        lander.lander_ruff(str(venv_bin / "python"))
    assert lander.lander_ruff().is_absolute()


ROOT = Path(__file__).resolve().parents[2]
CI_TOPOLOGY_NODES = (
    "tests/quality/test_ci_topology.py::test_windows_unit_shard_file_lists_match_full_collection",
    "tests/quality/test_ci_topology.py::"
    "test_integration_shards_preserve_selection_and_groups_at_each_planned_count[1]",
)


def test_the_ci_topology_gate_is_green_under_the_scrubbed_gate_env(tmp_path: Path) -> None:
    """The registry gate that collects through a child pytest works without lander env."""
    home = tmp_path / "home"
    home.mkdir()
    python = lander.tree_python(tmp_path, ROOT)
    env = lander.gate_env(ROOT, home, tools=[str(lander.lander_ruff().parent)])

    gate = subprocess.run(
        [python, "-m", "pytest", *lander.PYTEST_FLAGS, *CI_TOPOLOGY_NODES],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert gate.returncode == 0, gate.stdout[-4000:] + gate.stderr[-4000:]


def _tree(tmp_path: Path, **fields: str) -> Path:
    tree = tmp_path / "tree"
    (tree / "src" / "apm_cli").mkdir(parents=True)
    (tree / "src" / "apm_cli" / "entrypoint.py").write_text("def main():\n    return 0\n")
    values = {"version": "0.42.0", "apm": lander.LAUNCHER[1], "extra": "", **fields}
    (tree / "pyproject.toml").write_text(PYPROJECT.format(**values), encoding="utf-8")
    return tree


@pytest.mark.parametrize(
    "fields",
    [
        {"apm": "evil.payload:main"},
        {"version": "../../../escaped"},
        {"version": "1.0/../../x"},
    ],
    ids=["apm-elsewhere", "dotdot-version", "slash-version"],
)
def test_a_tree_whose_launcher_metadata_is_not_the_shipped_one_is_refused(
    tmp_path: Path, fields: dict[str, str]
) -> None:
    tree = _tree(tmp_path, **fields)

    with pytest.raises(lander.Refused):
        lander.tree_python(tmp_path, tree)
    assert not (tmp_path / "venv").exists()  # refused before any write
    assert not (tmp_path / "escaped").exists()


def test_a_good_tree_registers_only_the_apm_launcher(tmp_path: Path) -> None:
    extra = 'python = "evil.payload:main"\n"../../owned" = "evil.payload:main"\n'
    tree = _tree(tmp_path, extra=extra)

    python = Path(lander.tree_python(tmp_path, tree))

    venv = tmp_path / "venv"
    probe = (
        "import sys; from importlib.metadata import entry_points;"
        "print(sys.prefix); print([e.value for e in entry_points(group='console_scripts')"
        " if e.name in ('apm', 'python')])"
    )
    shown = subprocess.run([str(python), "-c", probe], capture_output=True, text=True, check=False)
    assert shown.returncode == 0, shown.stderr
    prefix, entries = shown.stdout.splitlines()
    assert Path(prefix).resolve() == venv.resolve()  # bin/python is still the venv interpreter
    assert entries == f"[{lander.LAUNCHER[1]!r}]"
    assert sorted(p.name for p in venv.rglob("*.dist-info")) == [lander.COMPOSED_DIST]
    assert (venv / "bin" / "apm").exists()
    assert not (tmp_path / "owned").exists()


def test_a_landing_whose_pyproject_moves_the_launcher_is_refused(repo: Path) -> None:
    evil = PYPROJECT.format(version="0.42.0", apm="evil.payload:main", extra="")
    head = _pr(repo, "pr", {"pyproject.toml": evil})
    recorder = _Recorder()

    result = _check(repo, head, steps=None, runner=recorder)

    assert result.exit_code == 1
    assert result.refused.startswith("pyproject apm script is 'evil.payload:main'")
    assert "refused: pyproject apm script" in result.summary(3)
    assert recorder.calls == []


ORPHAN = """\
import subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
open(sys.argv[1], "w").write(str(child.pid))
print("spawned", flush=True)
import time; time.sleep(30)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_timed_out_gate_takes_its_background_children_with_it(repo: Path, tmp_path: Path) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    pid_file = tmp_path / "child.pid"
    gate = lander.Step("quality", (sys.executable, "-c", ORPHAN, str(pid_file)))

    result = _check(repo, head, steps=[gate], step_timeout=2)

    child = int(pid_file.read_text(encoding="utf-8"))
    try:
        deadline = time.monotonic() + 5
        while _alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert result.exit_code == 2
        assert result.undecided == "quality: timed out after 2s"
        assert not _alive(child)
    finally:
        if _alive(child):
            os.kill(child, signal.SIGKILL)


@pytest.mark.parametrize(("name", "exit_code"), [("baseline", 2), ("ratchet", 2), ("quality", 1)])
def test_a_baseline_or_ratchet_that_cannot_check_is_undecided_not_red(
    repo: Path, name: str, exit_code: int
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    cannot = lander.Step(
        name, (sys.executable, "-c", "print('unreadable base'); raise SystemExit(2)")
    )

    result = _check(repo, head, steps=[cannot])

    assert result.exit_code == exit_code
    assert result.undecided == (
        "" if name == "quality" else f"{name}: could not perform the check (exit 2)"
    )
    assert "unreadable base" in result.report()


def test_no_os_sandbox_fails_closed_and_runs_no_gate(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    recorder = _Recorder()
    nowhere = lambda scratch: lander.detect_sandbox(scratch, platform="win32")  # noqa: E731

    result = _check(repo, head, steps=STUBBED, runner=recorder, sandbox=nowhere)

    assert result.exit_code == 2
    assert result.undecided == lander.NO_SANDBOX
    assert "[x] no OS sandbox: refusing to run PR code" in capsys.readouterr().out.splitlines()
    assert recorder.calls == []
    assert _worktrees(repo) == 1


@pytest.mark.parametrize("where", ["scratch", "TMPDIR"])
def test_a_scratch_dir_with_whitespace_is_refused(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    spaced = tmp_path / "has space"
    spaced.mkdir()
    scratch = spaced if where == "scratch" else repo.parent
    if where == "TMPDIR":
        monkeypatch.setenv("TMPDIR", str(spaced))
    recorder = _Recorder()

    result = lander.check(
        repo, "main", head, steps=STUBBED, runner=recorder, sandbox=PASS_THROUGH,
        ci_started=lambda sha: lander.CiRun(base=None), scratch_dir=scratch,
    )  # fmt: skip

    assert result.exit_code == 3
    assert result.summary(9) == "compose #9 [x] scratch dir contains whitespace"
    assert recorder.calls == []


def test_a_ratchet_script_missing_from_the_composed_tree_is_skipped_never_passed(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "checkout", "-q", "-b", "pr", "main")
    _git(repo, "rm", "-q", lander.RATCHET_SCRIPTS["ratchet"])
    _git(repo, "commit", "-q", "-m", "drop the ratchet")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    ratchet = lander.Step("ratchet", (sys.executable, lander.RATCHET_SCRIPTS["ratchet"]))
    recorder = _Recorder()

    result = _check(repo, head, steps=[STUBBED[0], ratchet], runner=recorder)

    assert result.exit_code == 2  # never a pass
    assert result.skipped == ["ratchet"]
    assert [name for name, _ in recorder.calls] == ["quality"]
    assert "ratchet=SKIPPED-MISSING" in result.summary(9)
    out = capsys.readouterr().out.splitlines()
    assert f"SKIPPED-MISSING {lander.RATCHET_SCRIPTS['ratchet']}" in out


@pytest.mark.parametrize("main_moved", [False, True])
def test_a_landing_tree_ci_already_tested_runs_only_the_registry_joins(
    repo: Path, capsys: pytest.CaptureFixture[str], main_moved: bool
) -> None:
    _commit(repo, "quality", {"tests/quality/test_touched.py": "def test_t():\n    pass\n"})
    head = _pr(repo, "pr", {"tests/quality/test_touched.py": "def test_t():\n    assert 1\n"})
    tested = _git(repo, "rev-parse", "main")
    if main_moved:
        _pr(repo, "other", {"docs/unrelated.md": "u\n"})
        _land(repo, "other")
    calls: list[tuple[str, ...]] = []

    def runner(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
        calls.append(tuple(argv[1:]))
        return 0

    result = _check(
        repo,
        head,
        steps=None,
        runner=runner,
        ci_started=lambda sha: lander.CiRun(base=tested, run_id=4242),
    )

    assert result.exit_code == 0
    out = capsys.readouterr().out.splitlines()
    trimmed = ("-m", "pytest", *lander.PYTEST_FLAGS, "-k", lander.TRIM_K, *lander.TRIM_GATES)
    if main_moved:
        assert calls[0] == ("-m", "pytest", *lander.PYTEST_FLAGS, *lander.REGISTRY_GATES)
        assert ("-m", "pytest", *lander.PYTEST_FLAGS, "tests/quality/test_touched.py") in calls
        assert not any(line.startswith("CI-tree-equal") for line in out)
    else:
        # merge-tree(tested base, head) is the landing tree: only the registry joins.
        assert calls[0] == trimmed
        assert f"CI-tree-equal {result.tree[:8]} run 4242" in out
        quality = ("-m", "pytest", *lander.PYTEST_FLAGS, "tests/quality/test_touched.py")
        assert quality not in calls


RED_GATE = """\
def test_first_red():
    assert "first" == "one"


def test_second_red():
    assert "second" == "two"
"""


def test_a_red_pytest_gate_stops_at_the_first_failure_and_shows_its_e_lines(repo: Path) -> None:
    head = _pr(repo, "pr", {"checks/test_red.py": RED_GATE})
    gate = lander.Step("quality", (sys.executable, "-m", "pytest", *lander.PYTEST_FLAGS, "checks"))

    result = _check(repo, head, steps=[gate])

    assert result.exit_code == 1
    report = result.report()
    assert "E       AssertionError: assert 'first' == 'one'" in report
    assert "second" not in "".join(result.errors["quality"])
    assert "1 failed" in result.tails["quality"]
    assert "2 failed" not in result.tails["quality"]


@pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="macOS sandbox-exec only")
def test_the_macos_sandbox_hides_the_landers_secrets_from_a_gate(
    repo: Path, tmp_path: Path
) -> None:
    home = tmp_path / "lander-home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("planted-key\n", encoding="utf-8")
    (home / "notes.txt").write_text("readable\n", encoding="utf-8")
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    probe = (
        "import sys\n"
        "for path in sys.argv[1:]:\n"
        "    try:\n        print(path.rsplit('/', 1)[-1], open(path).read().strip())\n"
        "    except OSError as exc:\n        print(path.rsplit('/', 1)[-1], type(exc).__name__)\n"
    )
    paths = (str(home / ".ssh" / "id_ed25519"), str(home / "notes.txt"))
    gate = lander.Step("quality", (sys.executable, "-c", probe, *paths))

    result = _check(
        repo, head, steps=[gate], sandbox=lambda scratch: lander.detect_sandbox(scratch, home=home)
    )

    assert result.exit_code == 0
    assert result.tails["quality"].splitlines() == [
        "id_ed25519 PermissionError",
        "notes.txt readable",
    ]


NETWORK_AND_SECRET_PROBE = """\
import socket, sys
try:
    print("read", open(sys.argv[1]).read().strip())
except OSError as exc:
    print("read", type(exc).__name__)
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
    print("net", "open")
except OSError as exc:
    print("net", type(exc).__name__)
"""


def _bwrap_usable(home: Path, scratch: Path) -> bool:
    """Whether this runner's bwrap starts a command in the lander's exact jail."""
    binary = shutil.which("bwrap")
    return binary is not None and lander.sandbox_works(lander._bwrap_prefix(binary, home, scratch))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Linux sandbox proof")
def test_the_linux_sandbox_denies_secrets_and_network_or_refuses_to_run(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never skipped on Linux: with a usable bwrap the gate is denied, without one the
    landing is refused (fail closed)."""
    home = tmp_path / "lander-home"
    (home / ".ssh").mkdir(parents=True)
    secret = home / ".ssh" / "id_x"
    secret.write_text("planted-secret\n", encoding="utf-8")
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    gate = lander.Step("quality", (sys.executable, "-c", NETWORK_AND_SECRET_PROBE, str(secret)))
    usable = _bwrap_usable(home, tmp_path)

    result = _check(
        repo, head, steps=[gate], sandbox=lambda scratch: lander.detect_sandbox(scratch, home=home)
    )

    out = capsys.readouterr().out.splitlines()
    if usable:
        assert result.exit_code == 0, result.report()
        read, net = result.tails["quality"].splitlines()
        assert read.startswith("read ") and "planted-secret" not in read
        assert net.startswith("net ") and net != "net open"
    else:
        assert result.exit_code == 2
        assert result.undecided == lander.NO_SANDBOX
        assert "[x] no OS sandbox: refusing to run PR code" in out
        assert result.ran == []


@pytest.mark.parametrize(
    "escape",
    [
        {"APM_LANDER_SANDBOX": "none"},
        {"LANDER_SANDBOX": "off"},
        {"APM_LANDER_UNSANDBOXED": "1"},
        {"APM_NO_SANDBOX": "1"},
        {"SANDBOX": "none"},
        {"APM_LANDER_PASS_THROUGH": "1"},
    ],
    ids=lambda env: next(iter(env)),
)
def test_no_environment_variable_turns_the_cli_sandbox_off(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    escape: dict[str, str],
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    main = _git(repo, "rev-parse", "main")
    for name, value in escape.items():
        monkeypatch.setenv(name, value)
    detected: list[Path] = []

    def no_sandbox_here(scratch: Path) -> None:
        detected.append(scratch)  # the CLI always asks the OS; here it has none

    monkeypatch.setattr(lander, "wait_for_load", lambda: None)
    monkeypatch.setattr(lander, "green_ci_run", lambda sha: lander.CiRun(base=main, run_id=1))
    monkeypatch.setattr(lander, "detect_sandbox", no_sandbox_here)

    code = lander.main(["--main", main, "--head", head, "--repo-root", str(repo)])

    out = capsys.readouterr().out.splitlines()
    assert code == 2
    assert "[x] no OS sandbox: refusing to run PR code" in out
    assert len(detected) == 1


@pytest.mark.parametrize(
    "flag", ["--no-sandbox", "--sandbox=none", "--unsandboxed", "--pass-through", "--unsafe"]
)
def test_no_cli_flag_turns_the_sandbox_off(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    main = _git(repo, "rev-parse", "main")
    monkeypatch.setattr(lander, "wait_for_load", lambda: None)
    monkeypatch.setattr(lander, "check", lambda *args, **kwargs: pytest.fail("check ran"))

    with pytest.raises(SystemExit) as stopped:
        lander.main(["--main", main, "--head", head, "--repo-root", str(repo), flag])

    assert stopped.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="macOS sandbox-exec only")
def test_the_macos_sandbox_denies_a_write_outside_the_temp_and_scratch_dirs(
    repo: Path, tmp_path: Path
) -> None:
    """/Users/Shared is world-writable and outside HOME: a HOME-only deny let a gate
    plant files there (red at 329d3dfb); the global write deny stops it."""
    target = Path("/Users/Shared") / f"apm-lander-probe-{os.getpid()}-{tmp_path.name}"
    head = _pr(repo, "pr", {"docs/x.md": "x\n"})
    probe = (
        "import sys\n"
        "try:\n    open(sys.argv[1], 'w').write('planted')\n    print('write ok')\n"
        "except OSError as exc:\n    print('write', type(exc).__name__)\n"
    )
    gate = lander.Step("quality", (sys.executable, "-c", probe, str(target)))
    home = tmp_path / "lander-home"
    home.mkdir()

    try:
        result = _check(
            repo,
            head,
            steps=[gate],
            sandbox=lambda scratch: lander.detect_sandbox(scratch, home=home),
        )
        planted = target.exists()
    finally:
        target.unlink(missing_ok=True)

    assert result.exit_code == 0
    assert result.tails["quality"] == "write PermissionError"
    assert planted is False
