#!/usr/bin/env python3
"""Refuse an admin landing whose composed tree fails the quality gates.

Admin merges on ``main`` skip the merge_group run, the only CI that tests the
composed tree (main merged with the PR). Two PRs that are green alone can land
red together. The lander runs this first, on the exact tree that would land::

    python scripts/lander_compose_check.py 6766
    python scripts/lander_compose_check.py --main <sha> --head <sha>

It waits while the 5-minute load is above 16, then:

1. fresh CI: the PR head needs a green ``CI`` pull_request run, and main must not
   have moved since that run started in a way that touches the PR's own files,
   ``tests/quality/``, ``.apm/architecture/`` or the bug ledger's rows (exit 4);
2. writes ``git merge-tree --write-tree MAIN HEAD`` (a conflict exits 1), commits
   it with parents MAIN and HEAD and checks it out as a temporary detached
   worktree;
3. runs there, serially and with no lander credentials: the registry gates (one
   pytest run) and ``python -m tests.quality.taxonomy --changed``; the other
   ``tests/quality`` modules whose inputs the PR touches (``quality_modules``);
   the architecture linter when the PR touches an architecture input
   (``arch_affected``) or main's last ``tier1 / Lint`` job is not green.

It never runs a whole suite. Exit 0 land, 1 red (a conflict or a failing step),
2 undecided (fetch, GitHub or git failure), 4 fresh CI on the merge ref needed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import site
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = "microsoft/apm"
CI_WORKFLOW = "CI"
MAIN_LINT_JOB = "tier1 / Lint"
ARCH_SKIPPED = "arch: unchanged by landing, main's last result stands"
FRESH_CI_NEEDED = "fresh CI on merge ref needed"
# Registry gates: add any new gate that judges a set of files here. They are static,
# take seconds and always run, whatever the PR's diff.
REGISTRY_GATES = (
    "tests/quality/test_lifecycle_bug_ledger.py",
    "tests/quality/test_quality_baselines.py",
    "tests/quality/test_known_cell_closing.py",
    "tests/quality/test_known_cells_cite_open_issues.py",
    "tests/quality/test_generated_obligations.py",
    "tests/quality/test_ci_topology.py",
)
STEP_NAMES = ("registry", "taxonomy", "quality", "arch")
PYTEST_FLAGS = ("-q", "-p", "no:cacheprovider", "-p", "no:xdist")
# A PR touching any of these can change the architecture linter's verdict.
ARCH_INPUTS = (
    "src/",
    ".apm/architecture/",
    "scripts/architecture_linter/",
    "scripts/lint_architecture_boundaries.py",
    "tests/fixtures/architecture",
)
# A main move touching any of these since the PR's CI run started needs fresh CI.
FRESH_CI_INPUTS = (
    "tests/quality/",
    ".apm/architecture/",
    "tests/fixtures/lifecycle_bug_ledger/bugs/",
)
QUALITY_DIR = "tests/quality/"
LOAD_LIMIT = 16.0
# The only lander variables the PR's code sees; tokens never pass.
_PASSED_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT")
_TOKENS = ("GH_TOKEN", "GITHUB_TOKEN")
_IDENTITY = {
    "GIT_AUTHOR_NAME": "apm lander",
    "GIT_AUTHOR_EMAIL": "lander@localhost",
    "GIT_COMMITTER_NAME": "apm lander",
    "GIT_COMMITTER_EMAIL": "lander@localhost",
}

Runner = Callable[[Sequence[str], Path, Mapping[str, str]], int]


class Undecidable(Exception):
    """The check could not decide (exit 2)."""


@dataclass(frozen=True)
class Step:
    """One gate command, run with the composed tree as its working directory."""

    name: str
    argv: tuple[str, ...]


@dataclass
class Result:
    """The verdict of one composed landing."""

    main: str
    head: str
    tree: str = ""
    conflict: bool = False
    stale: str = ""
    rcs: dict[str, int] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    wall: float = 0.0

    @property
    def exit_code(self) -> int:
        """0 land, 1 red, 4 fresh CI needed."""
        if self.stale:
            return 4
        if self.conflict or any(self.rcs.values()):
            return 1
        return 0

    def summary(self, pr: int | None) -> str:
        """The one summary line the lander reads."""
        label = f"compose #{pr if pr is not None else '-'}"
        refs = f"main={self.main[:8]} head={self.head[:8]}"
        if self.stale:
            return f"{label} {refs} {FRESH_CI_NEEDED}: {self.stale} wall={self.wall:.1f}s"
        if self.conflict:
            return f"{label} {refs} conflict wall={self.wall:.1f}s"
        steps = " ".join(f"{name}={rc}" for name, rc in self.rcs.items())
        return f"{label} {refs} tree={self.tree[:8]} {steps} wall={self.wall:.1f}s"


def arch_affected(paths: Iterable[str]) -> bool:
    """Whether a diff touching *paths* can change the architecture linter's verdict."""
    return any(path.startswith(ARCH_INPUTS) for path in paths)


def _is_quality_test(path: str) -> bool:
    return (
        path.startswith(QUALITY_DIR)
        and re.fullmatch(r"test_[^/]*\.py", path[len(QUALITY_DIR) :]) is not None
    )


def quality_modules(changed: Iterable[str], modules: Mapping[str, str]) -> list[str]:
    """The tests/quality modules (*modules*: path -> source) whose inputs *changed* touches.

    A changed test module runs, and so does every test module that names a changed
    non-test tests/quality file: its basename, or for a Python module its import name.
    The registry gates always run, so they are never repeated here.
    """
    changed = list(changed)
    selected = {path for path in changed if _is_quality_test(path) and path in modules}
    for path in changed:
        if not path.startswith(QUALITY_DIR) or _is_quality_test(path):
            continue
        name = path.rsplit("/", 1)[-1]
        names = [re.escape(name)]
        if name.endswith(".py"):
            names.append(rf"\b{re.escape(name[:-3])}\b")
        pattern = re.compile("|".join(names))
        selected.update(test for test, text in modules.items() if pattern.search(text))
    return sorted(selected - set(REGISTRY_GATES))


def _tree_quality_modules(tree: Path) -> dict[str, str]:
    return {
        f"{QUALITY_DIR}{path.name}": path.read_text(encoding="utf-8", errors="replace")
        for path in sorted((tree / QUALITY_DIR).glob("test_*.py"))
    }


def arch_workers(load5: float | None = None) -> int:
    """4 workers when the 5-minute load average is at most 8, else 1."""
    if load5 is None:
        try:
            load5 = os.getloadavg()[1]
        except OSError:
            return 1
    return 4 if load5 <= 8 else 1


def wait_for_load(
    load: Callable[[], Sequence[float]] = os.getloadavg,
    sleep: Callable[[float], None] = time.sleep,
    limit: float = LOAD_LIMIT,
) -> None:
    """Wait, 30 seconds at a time, while the 5-minute load average is above *limit*."""
    while (load5 := load()[1]) > limit:
        print(f"[i] waiting: 5-minute load {load5:.1f} > {limit:.0f}, sleeping 30s", flush=True)
        sleep(30)


def default_steps(python: str, workers: int, quality: Sequence[str]) -> list[Step]:
    """The real gates: registry gates, taxonomy, the PR's quality modules, the arch linter."""
    steps = [
        Step("registry", (python, "-m", "pytest", *PYTEST_FLAGS, *REGISTRY_GATES)),
        Step("taxonomy", (python, "-m", "tests.quality.taxonomy", "--changed")),
    ]
    if quality:
        steps.append(Step("quality", (python, "-m", "pytest", *PYTEST_FLAGS, *quality)))
    arch = (
        python,
        "scripts/lint_architecture_boundaries.py",
        "--root",
        ".",
        "--workers",
        str(workers),
    )
    return [*steps, Step("arch", arch)]


def pr_env(tree: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The minimal environment the PR's code runs with: no token, no PAT."""
    source = os.environ if environ is None else environ
    env = {name: source[name] for name in _PASSED_ENV if name in source}
    env = {
        name: value
        for name, value in env.items()
        if name not in _TOKENS and not name.endswith(("_TOKEN", "_PAT"))
    }
    env["PYTHONPATH"] = os.pathsep.join((str(tree / "src"), str(tree)))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_step(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
    """Run one gate command; its output streams to the lander's terminal."""
    try:
        gate = subprocess.run(list(argv), cwd=cwd, env=dict(env), check=False)  # noqa: S603
        return gate.returncode
    except OSError as exc:
        raise Undecidable(f"could not run {argv[0]} ({exc})") from exc


def _run(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 - list argv, no shell
            list(argv),
            cwd=cwd,
            env=None if env is None else dict(env),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise Undecidable(f"could not run {argv[0]} ({exc})") from exc


def git(repo: Path, *args: str, env: Mapping[str, str] | None = None) -> str:
    """``git <args>``'s stdout; a failure is undecidable."""
    out = _run(["git", *args], repo, env)
    if out.returncode != 0:
        detail = (out.stderr.strip().splitlines() or [""])[-1]
        raise Undecidable(f"'git {' '.join(args)}' failed ({detail})")
    return out.stdout.strip()


def merged_tree(repo: Path, main: str, head: str) -> str | None:
    """The clean merge tree of *head* onto *main*, or None on a conflict.

    merge-tree prints a tree id on a conflict too, so the exit code decides.
    """
    out = _run(["git", "merge-tree", "--write-tree", main, head], repo)
    if out.returncode == 1:
        return None
    if out.returncode != 0 or not out.stdout.strip():
        detail = (out.stderr.strip().splitlines() or [""])[-1]
        raise Undecidable(f"git merge-tree failed ({detail})")
    return out.stdout.splitlines()[0].strip()


def landing_paths(repo: Path, main: str, head: str) -> list[str]:
    """The files the PR's own diff touches (merge base to head)."""
    base = git(repo, "merge-base", main, head)
    return git(repo, "diff", "--name-only", base, head).splitlines()


def _gh_json(path: str) -> object:
    out = _run(["gh", "api", path], Path.cwd())
    if out.returncode != 0:
        raise Undecidable(f"gh api {path} failed")
    return json.loads(out.stdout)


def main_arch_green(main_sha: str, fetch: Callable[[str], object] = _gh_json) -> bool:
    """Whether main's push run at *main_sha* has a ``tier1 / Lint`` job that succeeded.

    Red, missing (no run yet) or unknown (an API failure) is not green.
    """
    try:
        runs = fetch(f"repos/{REPO}/actions/runs?head_sha={main_sha}&event=push&per_page=100")
        conclusions = []
        for run in runs["workflow_runs"]:
            jobs = fetch(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
            conclusions += [
                job["conclusion"] for job in jobs["jobs"] if job["name"] == MAIN_LINT_JOB
            ]
    except (Undecidable, KeyError, TypeError, ValueError):
        return False
    return bool(conclusions) and all(c == "success" for c in conclusions)


def green_ci_started(head_sha: str, fetch: Callable[[str], object] = _gh_json) -> str | None:
    """``run_started_at`` of the head's latest successful pull_request CI run, else None."""
    path = f"repos/{REPO}/actions/runs?head_sha={head_sha}&event=pull_request&status=success&per_page=100"
    try:
        runs = fetch(path)["workflow_runs"]
        starts = [
            run["run_started_at"]
            for run in runs
            if run["name"] == CI_WORKFLOW and run["conclusion"] == "success"
        ]
    except (KeyError, TypeError) as exc:
        raise Undecidable(f"unreadable workflow runs for {head_sha} ({exc})") from exc
    return max(starts, default=None)


def stale_ci(
    repo: Path, main: str, head: str, paths: list[str], started: Callable[[str], str | None]
) -> str:
    """Why the head's green CI no longer vouches for landing on *main*, else ''."""
    when = started(head)
    if when is None:
        return f"no green {CI_WORKFLOW} pull_request run on {head[:8]}"
    main_then = git(repo, "log", "-1", "--first-parent", "--format=%H", f"--before={when}", main)
    if main_then == main:
        return ""
    if not main_then:
        return f"main has no commit before the CI run started at {when}"
    moved = set(git(repo, "diff", "--name-only", main_then, main).splitlines())
    touched = sorted(path for path in moved if path in paths or path.startswith(FRESH_CI_INPUTS))
    if touched:
        return f"main moved since {main_then[:8]} ({when}) touching {', '.join(touched[:5])}"
    return ""


def _arch_needed(paths: list[str], main: str, green: Callable[[str], bool] | bool) -> bool:
    if arch_affected(paths):
        return True
    if not (green(main) if callable(green) else green):
        print("arch: main's last tier1 / Lint is not green; running the architecture linter")
        return True
    print(ARCH_SKIPPED)
    return False


def tree_python(scratch: Path, tree: Path) -> str:
    """A scratch venv's python that imports *tree*'s code before the lander's packages.

    Gate tests spawn ``python`` without PYTHONPATH; in this venv they still import the
    composed tree's ``apm_cli`` (a ``.pth`` line), never the lander checkout's.
    """
    venv = scratch / "venv"
    made = _run([sys.executable, "-m", "venv", "--without-pip", str(venv)], scratch)
    if made.returncode != 0:
        raise Undecidable("could not create the gate venv")
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    out = _run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], scratch
    )
    if out.returncode != 0:
        raise Undecidable("could not locate the gate venv's site-packages")
    lines = [str(tree / "src"), str(tree), *site.getsitepackages()]
    (Path(out.stdout.strip()) / "lander_tree.pth").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    return str(python)


def _composed_worktree(repo: Path, tree: str, main: str, head: str, scratch: Path) -> Path:
    env = {**os.environ, **_IDENTITY}
    commit = git(
        repo, "commit-tree", tree, "-p", main, "-p", head, "-m", "lander compose check", env=env
    )
    path = scratch / "tree"
    git(repo, "worktree", "add", "--detach", "--quiet", str(path), commit)
    return path


def _run_gates(
    worktree: Path,
    scratch: Path,
    paths: list[str],
    steps: Sequence[Step] | None,
    run_arch: bool,
    runner: Runner,
    result: Result,
) -> list[str]:
    if steps is None:
        quality = quality_modules(paths, _tree_quality_modules(worktree))
        steps = default_steps(tree_python(scratch, worktree), arch_workers(), quality)
        names = list(STEP_NAMES)
    else:
        names = [step.name for step in steps]
    env = pr_env(worktree)
    for step in steps:
        if step.name == "arch" and not run_arch:
            continue
        result.ran.append(step.name)
        result.rcs[step.name] = runner(step.argv, worktree, env)
    return names


def check(
    repo: Path,
    main: str,
    head: str,
    *,
    steps: Sequence[Step] | None = None,
    runner: Runner = run_step,
    main_green: Callable[[str], bool] | bool = main_arch_green,
    ci_started: Callable[[str], str | None] = green_ci_started,
    scratch_dir: Path | None = None,
) -> Result:
    """Judge the landing of *head* onto *main* on its composed tree."""
    started = time.monotonic()
    result = Result(
        main=git(repo, "rev-parse", f"{main}^{{commit}}"),
        head=git(repo, "rev-parse", f"{head}^{{commit}}"),
    )
    paths = landing_paths(repo, result.main, result.head)
    result.stale = stale_ci(repo, result.main, result.head, paths, ci_started)
    tree = None if result.stale else merged_tree(repo, result.main, result.head)
    if tree is None:
        result.conflict = not result.stale
        result.wall = time.monotonic() - started
        return result
    result.tree = tree
    run_arch = _arch_needed(paths, result.main, main_green)
    scratch = Path(tempfile.mkdtemp(prefix="apm-lander-", dir=scratch_dir))
    try:
        worktree = _composed_worktree(repo, tree, result.main, result.head, scratch)
        try:
            names = _run_gates(worktree, scratch, paths, steps, run_arch, runner, result)
        finally:
            _run(["git", "worktree", "remove", "--force", str(worktree)], repo)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    result.rcs = {name: result.rcs.get(name, 0) for name in names}
    result.wall = time.monotonic() - started
    return result


def resolve(repo: Path, pr: int | None, main: str | None, head: str | None) -> tuple[str, str]:
    """MAIN and HEAD shas: fetched from origin unless both are given."""
    if main is None:
        git(repo, "fetch", "--quiet", "--no-tags", "origin", "main")
        main = git(repo, "rev-parse", "FETCH_HEAD")
    if head is None:
        if pr is None:
            raise Undecidable("give a PR number or --head")
        out = _run(["gh", "pr", "view", str(pr), "--repo", REPO, "--json", "headRefOid"], repo)
        if out.returncode != 0:
            raise Undecidable(f"gh pr view {pr} failed")
        head = json.loads(out.stdout)["headRefOid"]
        git(repo, "fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{pr}/head")
        if git(repo, "rev-parse", "FETCH_HEAD") != head:
            raise Undecidable(f"refs/pull/{pr}/head is not {head}; the PR moved, rerun")
    return main, head


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", nargs="?", type=int, help="the PR number to land")
    parser.add_argument("--main", help="main sha (skips fetching origin main)")
    parser.add_argument("--head", help="PR head sha (skips the GitHub lookup)")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="a checkout of the repo")
    parser.add_argument(
        "--scratch-dir", type=Path, default=None, help="parent of the temporary worktree"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Print the summary line; exit 0 land, 1 red, 2 undecided, 4 fresh CI needed."""
    args = _parse_args(argv)
    repo = args.repo_root.resolve()
    wait_for_load()
    try:
        main_sha, head_sha = resolve(repo, args.pr, args.main, args.head)
        result = check(repo, main_sha, head_sha, scratch_dir=args.scratch_dir)
    except Undecidable as exc:
        print(f"[x] compose #{args.pr if args.pr is not None else '-'}: could not decide: {exc}")
        return 2
    print(result.summary(args.pr))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
