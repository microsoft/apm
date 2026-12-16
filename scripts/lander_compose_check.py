#!/usr/bin/env python3
"""Refuse an admin landing whose composed tree fails the quality gates.

Admin merges on ``main`` skip the merge_group run, the only CI that tests the
composed tree (main merged with the PR). Two PRs that are green alone can land
red together. The lander runs this first, on the exact tree that would land::

    python scripts/lander_compose_check.py 6766
    python scripts/lander_compose_check.py --main <sha> --head <sha>

It writes ``git merge-tree --write-tree MAIN HEAD`` (a conflict exits 1), commits
that tree with parents MAIN and HEAD, checks it out as a temporary detached
worktree and runs, serially, ``pytest tests/quality`` and the architecture linter
in it. The linter runs only when the PR's own diff touches an architecture input
(``arch_affected``) or main's last ``tier1 / Lint`` job is not green. The PR's
code runs with a minimal environment that carries no lander credentials.

Exit 0 when every step passes, 1 on a conflict or a failing step, 2 when the
check could not decide (fetch, GitHub or git failure).
"""

from __future__ import annotations

import argparse
import json
import os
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
MAIN_LINT_JOB = "tier1 / Lint"
ARCH_SKIPPED = "arch: unchanged by landing, main's last result stands"
# A PR touching any of these can change the architecture linter's verdict.
ARCH_INPUTS = (
    "src/",
    ".apm/architecture/",
    "scripts/architecture_linter/",
    "scripts/lint_architecture_boundaries.py",
    "tests/fixtures/architecture",
)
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
    rcs: dict[str, int] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    wall: float = 0.0

    @property
    def exit_code(self) -> int:
        """0 when the landing composes green, else 1."""
        if self.conflict or any(self.rcs.values()):
            return 1
        return 0

    def summary(self, pr: int | None) -> str:
        """The one summary line the lander reads."""
        label = f"compose #{pr if pr is not None else '-'}"
        refs = f"main={self.main[:8]} head={self.head[:8]}"
        if self.conflict:
            return f"{label} {refs} conflict wall={self.wall:.1f}s"
        steps = " ".join(f"{name}={rc}" for name, rc in self.rcs.items())
        return f"{label} {refs} tree={self.tree[:8]} {steps} wall={self.wall:.1f}s"


def arch_affected(paths: Iterable[str]) -> bool:
    """Whether a diff touching *paths* can change the architecture linter's verdict."""
    return any(path.startswith(ARCH_INPUTS) for path in paths)


def arch_workers(load5: float | None = None) -> int:
    """4 workers when the 5-minute load average is at most 8, else 1."""
    if load5 is None:
        try:
            load5 = os.getloadavg()[1]
        except OSError:
            return 1
    return 4 if load5 <= 8 else 1


def default_steps(python: str, workers: int) -> list[Step]:
    """The real gates: tests/quality, then the architecture linter."""
    return [
        Step(
            "quality",
            (
                python,
                "-m",
                "pytest",
                "tests/quality",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "no:xdist",
            ),
        ),
        Step(
            "arch",
            (
                python,
                "scripts/lint_architecture_boundaries.py",
                "--root",
                ".",
                "--workers",
                str(workers),
            ),
        ),
    ]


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


def _steps_to_run(
    steps: Sequence[Step], paths: list[str], main: str, green: Callable[[str], bool] | bool
) -> list[Step]:
    if arch_affected(paths):
        return list(steps)
    if not (green(main) if callable(green) else green):
        print("arch: main's last tier1 / Lint is not green; running the architecture linter")
        return list(steps)
    print(ARCH_SKIPPED)
    return [step for step in steps if step.name != "arch"]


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


def check(
    repo: Path,
    main: str,
    head: str,
    *,
    steps: Sequence[Step] | None = None,
    runner: Runner = run_step,
    main_green: Callable[[str], bool] | bool = main_arch_green,
    scratch_dir: Path | None = None,
) -> Result:
    """Judge the landing of *head* onto *main* on its composed tree."""
    started = time.monotonic()
    result = Result(
        main=git(repo, "rev-parse", f"{main}^{{commit}}"),
        head=git(repo, "rev-parse", f"{head}^{{commit}}"),
    )
    tree = merged_tree(repo, result.main, result.head)
    if tree is None:
        result.conflict = True
        result.wall = time.monotonic() - started
        return result
    result.tree = tree
    paths = landing_paths(repo, result.main, result.head)
    gates = default_steps(sys.executable, arch_workers()) if steps is None else steps
    to_run = [step.name for step in _steps_to_run(gates, paths, result.main, main_green)]
    scratch = Path(tempfile.mkdtemp(prefix="apm-lander-", dir=scratch_dir))
    try:
        worktree = _composed_worktree(repo, tree, result.main, result.head, scratch)
        try:
            env = pr_env(worktree)
            if steps is None:
                gates = default_steps(tree_python(scratch, worktree), arch_workers())
            for step in (step for step in gates if step.name in to_run):
                result.ran.append(step.name)
                result.rcs[step.name] = runner(step.argv, worktree, env)
        finally:
            _run(["git", "worktree", "remove", "--force", str(worktree)], repo)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    result.rcs = {step.name: result.rcs.get(step.name, 0) for step in gates}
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
    """Print the summary line; exit 0 green, 1 refused, 2 undecidable."""
    args = _parse_args(argv)
    repo = args.repo_root.resolve()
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
