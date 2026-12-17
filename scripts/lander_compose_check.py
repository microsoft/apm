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
3. runs there, serially, each gate under ``gate_env`` (an allowlist with a
   throwaway HOME, so PR code never sees lander credentials; PATH keeps only
   absolute entries, led by the lander's own version-checked ruff, and a scratch
   venv registers the tree as the installed project): the registry gates
   (one pytest run), ``python -m tests.quality.taxonomy --changed``, the ledger
   modelling baseline and the complexity ratchet against MAIN; the other
   ``tests/quality`` modules whose inputs the PR touches (``quality_modules``);
   ``ruff check`` and ``ruff format --check`` on the PR's touched ``.py`` files as
   composed (a duplicate def only composition makes); pylint R0801 on
   ``DUPLICATION_SCOPE`` when the PR touches it; and always the architecture linter.
   A timeout, a missing tool or a kill by signal is undecided (exit 2), never red;
   each failing step's output tail is printed (``--log-dir`` keeps it all).

It prints ``COMPOSED_MAIN=<sha> COMPOSED_HEAD=<sha>``: the lander passes the signed
head and the fetched main, and re-composes if main moves before the merge.

Every gate runs inside an OS sandbox (``detect_sandbox``: ``sandbox-exec`` on
macOS, ``bwrap`` on Linux) with no network, no writes outside the temp, device
and scratch dirs, and no reads of
the lander's secrets; with no sandbox it fails closed and runs no gate (exit 2).
A gate is capped at 3600 s. A ratchet script missing from the composed tree is
SKIPPED-MISSING, never a pass. When the landing tree is the one the cited green
CI run tested (CI-tree-equal), only the cross-PR registry joins run. A scratch
dir or TMPDIR with whitespace is refused (exit 3).

It never runs a whole suite. Exit 0 land, 1 red (a conflict or a failing step),
2 undecided (fetch, GitHub or git failure), 3 unsafe scratch dir, 4 fresh CI on the
merge ref needed.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import signal
import site
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = "microsoft/apm"
CI_WORKFLOW = "CI"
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
STEP_NAMES = (
    "registry",
    "taxonomy",
    "baseline",
    "ratchet",
    "quality",
    "ruff",
    "format",
    "pylint",
    "arch",
)
# R0801 duplication scope, run when the PR touches it.
DUPLICATION_SCOPE = ("src/apm_cli/", "scripts/architecture_linter/")
STEP_TIMEOUT = 3600.0  # the gate cap: no gate runs longer
# When the landing tree equals the tree the cited green CI run tested, only the
# cross-PR registry joins run (CI already ran the rest on this exact tree).
TRIM_GATES = (
    "tests/quality/test_lifecycle_bug_ledger.py",
    "tests/quality/test_known_cell_closing.py",
    "tests/quality/test_known_cells_cite_open_issues.py",
)
TRIM_K = "not test_lifecycle_bug_ledger_regression_nodeids_exist"
# Ratchet scripts a gate runs from the composed tree; a missing one is SKIPPED-MISSING.
RATCHET_SCRIPTS = {
    "baseline": "scripts/check_ledger_modelling_baseline.py",
    "ratchet": "scripts/check_complexity_ratchet.py",
}
# Host paths the macOS gate profile lets PR code write (plus the scratch dir).
GATE_WRITABLE = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/dev")  # noqa: S108
NO_SANDBOX = "no OS sandbox: refusing to run PR code"
WHITESPACE = "scratch dir contains whitespace"
# Lander secrets a sandboxed gate may not read, relative to the lander's HOME.
SECRET_PATHS = (".config/gh", ".ssh", ".copilot", "Library/Keychains")
SECRET_FILES = (".git-credentials", ".netrc")
ERROR_LINES = 25
RUFF_PIN = "ruff 0.15."
TAIL_LINES = 20
# The one console script the gate venv registers, and the dist-info it lives in (a
# constant: never derived from the composed tree's metadata).
LAUNCHER = ("apm", "apm_cli.entrypoint:main")
COMPOSED_DIST = "apm_cli-0.0.0+composed.dist-info"
_PLAIN_VERSION = re.compile(r"[0-9]+(\.[0-9]+)*([A-Za-z0-9.+-]{0,40})")
# Gates whose exit 2 means "could not perform the check" (undecided, never red).
EXIT_2_UNDECIDED = frozenset({"baseline", "ratchet"})
KILL_GRACE = 5.0
PYTEST_FLAGS = ("-q", "-x", "-p", "no:cacheprovider", "-p", "no:xdist")
# A main move touching any of these since the PR's CI run started needs fresh CI.
FRESH_CI_INPUTS = (
    "tests/quality/",
    ".apm/architecture/",
    "tests/fixtures/lifecycle_bug_ledger/bugs/",
)
QUALITY_DIR = "tests/quality/"
LOAD_LIMIT = 16.0
ARCH_LINTER = "lint_architecture_boundaries"
# The only lander variables a gate sees; HOME and every config dir are a throwaway.
_PASSED_ENV = ("PATH", "LANG")
_IDENTITY = {
    "GIT_AUTHOR_NAME": "apm lander",
    "GIT_AUTHOR_EMAIL": "lander@localhost",
    "GIT_COMMITTER_NAME": "apm lander",
    "GIT_COMMITTER_EMAIL": "lander@localhost",
}

# A runner returns the step's exit code, or (exit code, output).
Runner = Callable[[Sequence[str], Path, Mapping[str, str]], "int | tuple[int, str]"]


class Undecidable(Exception):
    """The check could not decide (exit 2)."""

    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        self.output = output


class Refused(Exception):
    """The composed tree may not land as it is (a red verdict, exit 1)."""


@dataclass(frozen=True)
class Sandbox:
    """An OS-enforced sandbox every gate command runs inside (*prefix* + argv)."""

    name: str
    prefix: tuple[str, ...]

    def wrap(self, argv: Sequence[str]) -> tuple[str, ...]:
        """The gate command, run inside this sandbox."""
        return (*self.prefix, *argv)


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
    undecided: str = ""
    refused: str = ""
    blocked: str = ""
    trimmed: str = ""
    skipped: list[str] = field(default_factory=list)
    rcs: dict[str, int] = field(default_factory=dict)
    tails: dict[str, str] = field(default_factory=dict)
    errors: dict[str, list[str]] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    wall: float = 0.0

    @property
    def exit_code(self) -> int:
        """0 land, 1 red, 2 undecided, 3 unsafe scratch dir, 4 fresh CI needed."""
        if self.blocked:
            return 3
        if self.stale:
            return 4
        if self.undecided:
            return 2
        if self.refused or self.conflict or any(self.rcs.values()):
            return 1
        return 2 if self.skipped else 0

    def summary(self, pr: int | None) -> str:
        """The one summary line the lander reads."""
        label = f"compose #{pr if pr is not None else '-'}"
        if self.blocked:
            return f"{label} [x] {self.blocked}"
        refs = f"main={self.main[:8]} head={self.head[:8]}"
        if self.stale:
            return f"{label} {refs} {FRESH_CI_NEEDED}: {self.stale} wall={self.wall:.1f}s"
        if self.conflict:
            return f"{label} {refs} conflict wall={self.wall:.1f}s"
        if self.undecided:
            return f"{label} {refs} tree={self.tree[:8]} undecided: {self.undecided}"
        if self.refused:
            return f"{label} {refs} tree={self.tree[:8]} refused: {self.refused}"
        steps = " ".join(
            f"{name}={'SKIPPED-MISSING' if name in self.skipped else rc}"
            for name, rc in self.rcs.items()
        )
        return f"{label} {refs} tree={self.tree[:8]} {steps} wall={self.wall:.1f}s"

    def composed(self) -> str:
        """The exact refs judged, so the lander refuses a merge if main moved since."""
        return f"COMPOSED_MAIN={self.main} COMPOSED_HEAD={self.head}"

    def report(self) -> str:
        """The output tail of every step that failed or could not decide."""
        blocks = []
        for name, tail in self.tails.items():
            if self.rcs.get(name, 0) != 0 or self.undecided.startswith(f"{name}:"):
                errors = "".join(f"{line}\n" for line in self.errors.get(name, []))
                head = f"--- {name} rc={self.rcs.get(name, '?')} (E lines, last lines) ---"
                blocks.append(f"{head}\n{errors}{tail}")
        return "\n".join(blocks)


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


def _arch_linter_running() -> bool:
    """Whether another architecture linter runs on this host (unknown counts as yes)."""
    try:
        return _run(["pgrep", "-f", ARCH_LINTER], Path.cwd()).returncode == 0
    except Undecidable:
        return True


def _loadavg() -> Sequence[float]:
    """The host's load averages; OSError where the platform has none (Windows)."""
    getloadavg = getattr(os, "getloadavg", None)
    if getloadavg is None:
        raise OSError("no load average on this platform")
    return getloadavg()


def arch_workers(
    load: Callable[[], Sequence[float]] = _loadavg,
    running: Callable[[], bool] = _arch_linter_running,
) -> int:
    """4 workers when the 5-minute load is below 16 and no other linter runs, else 1."""
    try:
        quiet = load()[1] < LOAD_LIMIT
    except OSError:
        return 1
    return 4 if quiet and not running() else 1


def wait_for_load(
    load: Callable[[], Sequence[float]] = _loadavg,
    sleep: Callable[[float], None] = time.sleep,
    limit: float = LOAD_LIMIT,
) -> None:
    """Wait, 30 seconds at a time, while the 5-minute load average is above *limit*.

    An unknown load (no load average on this platform) does not wait.
    """
    while True:
        try:
            load5 = load()[1]
        except OSError:
            return
        if load5 <= limit:
            return
        print(f"[i] waiting: 5-minute load {load5:.1f} > {limit:.0f}, sleeping 30s", flush=True)
        sleep(30)


def lander_ruff(python: str = sys.executable) -> Path:
    """The lander's own pinned ruff: an absolute path beside the lander's interpreter.

    Never a composed-tree or relative PATH entry; a missing ruff or one that is not
    the uv.lock pin (``ruff 0.15.``) is undecided.
    """
    ruff = Path(python).absolute().parent / ("ruff.exe" if os.name == "nt" else "ruff")
    if not ruff.is_file():
        raise Undecidable(f"no ruff beside the lander's interpreter at {ruff}")
    version = _run([str(ruff), "--version"], ruff.parent)
    if version.returncode != 0 or not version.stdout.startswith(RUFF_PIN):
        found = version.stdout.strip() or version.stderr.strip()
        raise Undecidable(f"{ruff} is {found!r}, not the uv.lock pin {RUFF_PIN}x")
    return ruff


def default_steps(
    python: str,
    workers: int,
    quality: Sequence[str],
    touched_py: Sequence[str],
    duplication: bool,
    main: str,
    ruff: str,
    trim: bool = False,
) -> list[Step]:
    """The real gates, in order; quality, ruff and pylint only when the PR feeds them.

    *trim* (the landing tree is the one a green CI run tested) keeps only the
    cross-PR registry joins and drops the PR's quality modules.
    """
    registry = ("-k", TRIM_K, *TRIM_GATES) if trim else REGISTRY_GATES
    quality = () if trim else quality
    steps = [
        Step("registry", (python, "-m", "pytest", *PYTEST_FLAGS, *registry)),
        Step("taxonomy", (python, "-m", "tests.quality.taxonomy", "--changed", "--base-ref", main)),
        Step(
            "baseline", (python, "scripts/check_ledger_modelling_baseline.py", "--base-ref", main)
        ),
        Step("ratchet", (python, "scripts/check_complexity_ratchet.py", "--base-ref", main)),
    ]
    if quality:
        steps.append(Step("quality", (python, "-m", "pytest", *PYTEST_FLAGS, *quality)))
    if touched_py:
        steps.append(Step("ruff", (ruff, "check", "--no-cache", *touched_py)))
        steps.append(Step("format", (ruff, "format", "--check", "--no-cache", *touched_py)))
    if duplication:
        r0801 = ("--disable=all", "--enable=R0801", "--min-similarity-lines=10", "--fail-on=R0801")
        steps.append(Step("pylint", (python, "-m", "pylint", *r0801, *DUPLICATION_SCOPE)))
    linter = f"scripts/{ARCH_LINTER}.py"
    return [*steps, Step("arch", (python, linter, "--root", ".", "--workers", str(workers)))]


def gate_env(
    tree: Path, home: Path, environ: Mapping[str, str] | None = None, tools: Sequence[str] = ()
) -> dict[str, str]:
    """The environment every gate runs with: an allowlist and a throwaway *home*.

    Gates run PR-controlled code, so no token, PAT, gh or git config of the lander
    reaches them. *tools* (the lander's ruff directory) go first on PATH; a relative
    PATH entry is dropped, so a gate never runs a tool out of the composed tree.
    """
    source = os.environ if environ is None else environ
    env = {name: source[name] for name in _PASSED_ENV if name in source}
    entries = [*tools, *source.get("PATH", "").split(os.pathsep)]
    absolute = [entry for entry in entries if entry and os.path.isabs(entry)]
    if absolute:
        env["PATH"] = os.pathsep.join(dict.fromkeys(absolute))
    else:
        env.pop("PATH", None)
    env["PYTHONPATH"] = os.pathsep.join((str(tree / "src"), str(tree)))
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        env[name] = str(home)
    env["GH_CONFIG_DIR"] = str(home / "gh")
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _sbpl(path: str) -> str:
    if '"' in path or "\\" in path:
        raise Undecidable(f"cannot quote {path!r} in a sandbox profile")
    return f'"{path}"'


def macos_profile(home: Path, scratch: Path) -> str:
    """A sandbox-exec profile: no network, no writes outside the temp/device/scratch
    dirs (so no host path a later credentialed run executes), no reads of secrets."""
    home_ = os.path.realpath(home)
    secrets = " ".join(f"(subpath {_sbpl(f'{home_}/{rel}')})" for rel in SECRET_PATHS)
    files = " ".join(f"(literal {_sbpl(f'{home_}/{rel}')})" for rel in SECRET_FILES)
    writable = ("/private/var/folders", "/private/tmp", "/dev", os.path.realpath(scratch))
    allowed = " ".join(f"(subpath {_sbpl(path)})" for path in writable)
    return (
        "(version 1)\n(allow default)\n(deny network*)\n"
        "(deny file-write*)\n"
        f"(allow file-write* {allowed})\n"
        f"(deny file-read* {secrets} {files})\n"
    )


def _bwrap_prefix(binary: str, home: Path, scratch: Path) -> tuple[str, ...]:
    hide: list[str] = []
    for rel in SECRET_PATHS:
        if (home / rel).is_dir():
            hide += ["--tmpfs", str(home / rel)]
    for rel in SECRET_FILES:
        if (home / rel).exists():
            hide += ["--ro-bind", os.devnull, str(home / rel)]
    return (
        binary, "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/",
        "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",  # noqa: S108 - a fresh tmpfs
        "--bind", str(scratch), str(scratch), *hide,
    )  # fmt: skip


def sandbox_works(prefix: Sequence[str]) -> bool:
    """Whether the sandbox actually starts a command (a present but unusable one is none)."""
    true = shutil.which("true") or "/usr/bin/true"
    try:
        return _run([*prefix, true], Path("/")).returncode == 0
    except Undecidable:
        return False


def detect_sandbox(
    scratch: Path,
    home: Path | None = None,
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    probe: Callable[[Sequence[str]], bool] = sandbox_works,
) -> Sandbox | None:
    """The OS sandbox gates run in: sandbox-exec (macOS) or bwrap (Linux), else None.

    None means no gate may run (fail closed); there is no unsandboxed fallback, and
    no flag or environment variable selects one.
    """
    home = Path.home() if home is None else home
    sandbox = None
    if platform == "darwin" and (binary := which("sandbox-exec")):
        # Inline (-p), never a file: the scratch dir is gate-writable, so a profile
        # file there could be rewritten by one gate to unjail the next.
        sandbox = Sandbox("sandbox-exec", (binary, "-p", macos_profile(home, scratch)))
    elif platform.startswith("linux") and (binary := which("bwrap")):
        sandbox = Sandbox("bwrap", _bwrap_prefix(binary, home, scratch))
    return sandbox if sandbox is not None and probe(sandbox.prefix) else None


def _text(output: object) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output if isinstance(output, str) else ""


def _group_alive(proc: subprocess.Popen) -> bool:
    proc.poll()  # reap the leader, so a zombie does not count as alive
    try:
        os.killpg(proc.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM, then SIGKILL, the gate's whole process group (its children too)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + KILL_GRACE
        while time.monotonic() < deadline and _group_alive(proc):
            time.sleep(0.1)
        if not _group_alive(proc):
            return


def run_step(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float = STEP_TIMEOUT
) -> tuple[int, str]:
    """Run one gate command in its own process group; (exit code, output).

    A timeout, a missing tool or a kill by signal is undecided, never red. On a
    timeout the whole group is killed, so no child of the gate outlives it.
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 - list argv, no shell
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        raise Undecidable(f"could not run {argv[0]} ({exc})") from exc
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        output, _ = proc.communicate()
        raise Undecidable(f"timed out after {timeout:.0f}s", _text(output)) from None
    _kill_group(proc)  # a background child left behind by a finished gate
    if proc.returncode < 0:
        raise Undecidable(f"killed by signal {-proc.returncode}", output)
    return proc.returncode, output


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
    return git(repo, "diff", "--name-only", "--no-renames", base, head).splitlines()


def _gh_json(path: str) -> object:
    out = _run(["gh", "api", path], Path.cwd())
    if out.returncode != 0:
        raise Undecidable(f"gh api {path} failed")
    return json.loads(out.stdout)


@dataclass(frozen=True)
class CiRun:
    """The green CI run a landing cites: the base it tested, never a timestamp guess."""

    base: str | None
    run_id: int | None = None
    created_at: str = ""


def green_ci_run(head_sha: str, fetch: Callable[[str], object] = _gh_json) -> CiRun | None:
    """The head's latest successful pull_request CI run and the base SHA it tested.

    The tested base is the run's own ``pull_requests[0].base.sha``; a run without
    one (for example a fork PR) cites no base, so the landing needs fresh CI.
    """
    path = f"repos/{REPO}/actions/runs?head_sha={head_sha}&event=pull_request&status=success&per_page=100"
    try:
        runs = [
            run
            for run in fetch(path)["workflow_runs"]
            if run["name"] == CI_WORKFLOW
            and run["conclusion"] == "success"
            and run.get("head_sha", head_sha) == head_sha
        ]
        if not runs:
            return None
        run = max(runs, key=lambda candidate: candidate["created_at"])
        pulls = run.get("pull_requests") or []
        base = (pulls[0].get("base") or {}).get("sha") if pulls else None
    except (KeyError, TypeError, AttributeError) as exc:
        raise Undecidable(f"unreadable workflow runs for {head_sha} ({exc})") from exc
    return CiRun(base=base or None, run_id=run.get("id"), created_at=run["created_at"])


def _has_commit(repo: Path, sha: str) -> bool:
    if _run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], repo).returncode == 0:
        return True
    _run(["git", "fetch", "--quiet", "--no-tags", "origin", sha], repo)
    return _run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], repo).returncode == 0


def stale_ci(repo: Path, main: str, head: str, paths: list[str], cited: CiRun | None) -> str:
    """Why the head's green CI no longer vouches for landing on *main*, else ''.

    The base the run tested comes from the run itself; commit timestamps never
    stand in for it (a back-dated or fast-forwarded main cannot hide a move).
    """
    if cited is None:
        return f"no green {CI_WORKFLOW} pull_request run on {head[:8]}"
    if not cited.base:
        return f"green CI run {cited.run_id} recorded no tested base"
    if not _has_commit(repo, cited.base):
        return f"the tested base {cited.base[:8]} of run {cited.run_id} is not available"
    if cited.base == main:
        return ""
    moved = set(git(repo, "diff", "--name-only", "--no-renames", cited.base, main).splitlines())
    touched = sorted(path for path in moved if path in paths or path.startswith(FRESH_CI_INPUTS))
    if touched:
        return (
            f"main moved since the tested base {cited.base[:8]} touching {', '.join(touched[:5])}"
        )
    return ""


def ci_tree_equal(repo: Path, head: str, tree: str, cited: CiRun | None) -> str:
    """'CI-tree-equal <tree> run <id>' when the cited run tested this exact tree.

    That run tested merge-tree(tested base, head); only a cited run with a tested
    base and an id can trim.
    """
    if cited is None or not cited.base or cited.run_id is None:
        return ""
    if merged_tree(repo, cited.base, head) != tree:
        return ""
    return f"CI-tree-equal {tree[:8]} run {cited.run_id}"


def launcher_version(tree: Path) -> str:
    """The composed tree's version, if its pyproject declares exactly the shipped launcher.

    Refused (red) when ``apm`` is missing or points anywhere but ``LAUNCHER``, or the
    version is not a plain version string. Every other entry point is ignored.
    """
    try:
        project = tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        scripts = project.get("scripts", {})
        apm = scripts.get(LAUNCHER[0]) if isinstance(scripts, dict) else None
        version = project.get("version", "")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, KeyError, AttributeError) as exc:
        raise Refused(f"pyproject.toml declares no readable [project] ({exc})") from exc
    if apm != LAUNCHER[1]:
        raise Refused(f"pyproject apm script is {apm!r}, not {LAUNCHER[1]!r}")
    if not isinstance(version, str) or not _PLAIN_VERSION.fullmatch(version):
        raise Refused(f"pyproject version {version!r} is not a plain version")
    return version


def _contain(root: Path, path: Path) -> None:
    parent = os.path.realpath(path.parent)
    if os.path.commonpath([parent, str(root)]) != str(root):
        raise Undecidable(f"refusing to write {path} outside the gate venv")


def _write_new(root: Path, path: Path, text: str, mode: int = 0o644) -> None:
    """Create *path* under *root* only: no existing file, no symlink, no escape."""
    _contain(root, path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, mode), "w", encoding="utf-8") as handle:
        handle.write(text)


def tree_python(scratch: Path, tree: Path) -> str:
    """A scratch venv's python that imports *tree*'s code before the lander's packages.

    Gate tests spawn ``python`` without PYTHONPATH; in this venv they still import the
    composed tree's ``apm_cli`` (a ``.pth`` line), never the lander checkout's, and
    find the ``apm`` launcher a ``uv sync`` would install. Metadata only: no pip, no
    network, no dependency resolution.
    """
    version = launcher_version(tree)
    venv = scratch / "venv"
    if os.path.lexists(venv):
        raise Undecidable(f"the gate venv {venv} already exists")
    made = _run([sys.executable, "-m", "venv", "--without-pip", str(venv)], scratch)
    if made.returncode != 0:
        raise Undecidable("could not create the gate venv")
    root = Path(os.path.realpath(venv))
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    out = _run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], scratch
    )
    purelib = Path(out.stdout.strip())
    if out.returncode != 0 or purelib.is_symlink() or not purelib.is_dir():
        raise Undecidable("could not locate the gate venv's site-packages")
    lines = [str(tree / "src"), str(tree), *site.getsitepackages()]
    _write_new(root, purelib / "lander_tree.pth", "\n".join(lines) + "\n")
    dist = purelib / COMPOSED_DIST
    _contain(root, dist)
    os.mkdir(dist, 0o755)  # fails if it exists, link or not
    _write_new(
        root, dist / "METADATA", f"Metadata-Version: 2.1\nName: apm-cli\nVersion: {version}\n"
    )
    _write_new(
        root, dist / "entry_points.txt", f"[console_scripts]\n{LAUNCHER[0]} = {LAUNCHER[1]}\n"
    )
    _write_new(root, dist / "RECORD", "")
    module, _, function = LAUNCHER[1].partition(":")
    launcher = f"#!{python}\nimport sys\nfrom {module} import {function}\nsys.exit({function}())\n"
    _write_new(root, python.parent / LAUNCHER[0], launcher, 0o755)
    return str(python)


def _composed_worktree(repo: Path, tree: str, main: str, head: str, scratch: Path) -> Path:
    env = {**os.environ, **_IDENTITY}
    commit = git(
        repo, "commit-tree", tree, "-p", main, "-p", head, "-m", "lander compose check", env=env
    )
    path = scratch / "tree"
    git(repo, "worktree", "add", "--detach", "--quiet", str(path), commit)
    return path


def _real_steps(
    worktree: Path, scratch: Path, paths: list[str], main: str, ruff: Path, trim: bool
) -> list[Step]:
    quality = quality_modules(paths, _tree_quality_modules(worktree))
    touched_py = [path for path in paths if path.endswith(".py") and (worktree / path).is_file()]
    duplication = any(path.startswith(("src/", *DUPLICATION_SCOPE)) for path in paths)
    python = tree_python(scratch, worktree)
    workers = arch_workers()
    return default_steps(python, workers, quality, touched_py, duplication, main, str(ruff), trim)


def unsafe_log_dir(log_dir: Path, scratch_dir: Path | None = None) -> str:
    """Why *log_dir* is not lander-owned (a gate could write there), else ''.

    Logs are written outside the sandbox, so a log dir a gate can write to (the
    temp, device and scratch dirs) would let PR code plant a symlink into a host file.
    """
    roots = [*GATE_WRITABLE, tempfile.gettempdir(), os.environ.get("TMPDIR", "")]
    real = os.path.realpath(log_dir)
    for root in (os.path.realpath(r) for r in [*roots, scratch_dir or ""] if str(r)):
        if os.path.commonpath([real, root]) == root:
            return f"--log-dir {log_dir} is gate-writable (under {root})"
    return ""


def write_log(log_dir: Path, name: str, output: str) -> None:
    """Write ``<log_dir>/<name>.log`` without following a symlink at the dir or the file."""
    log_dir.mkdir(parents=True, exist_ok=True)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = os.open(log_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | nofollow
        handle = os.open(f"{name}.log", flags, 0o644, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(output)


def _record(result: Result, name: str, output: str, log_dir: Path | None) -> None:
    lines = output.splitlines()
    result.tails[name] = "\n".join(lines[-TAIL_LINES:])
    result.errors[name] = [line for line in lines if line.startswith("E ")][:ERROR_LINES]
    if log_dir is None:
        return
    try:
        write_log(log_dir, name, output)
    except OSError as exc:
        result.undecided = result.undecided or f"log: refused to write {name}.log ({exc})"


def _run_one(step: Step, worktree: Path, env: Mapping[str, str], runner: Runner) -> tuple[int, str]:
    outcome = runner(step.argv, worktree, env)
    return outcome if isinstance(outcome, tuple) else (outcome, "")


@dataclass
class _Plan:
    """What the gates of one landing run with."""

    worktree: Path
    scratch: Path
    paths: list[str]
    steps: Sequence[Step] | None
    runner: Runner
    sandbox: Sandbox
    trim: bool
    log_dir: Path | None


def _missing_ratchet(step: Step, worktree: Path) -> str:
    script = RATCHET_SCRIPTS.get(step.name)
    return script if script is not None and not (worktree / script).is_file() else ""


def _run_steps(plan: _Plan, steps: Sequence[Step], env: Mapping[str, str], result: Result) -> None:
    for step in steps:
        missing = _missing_ratchet(step, plan.worktree)
        if missing:
            print(f"SKIPPED-MISSING {missing}")
            result.skipped.append(step.name)
            continue
        result.ran.append(step.name)
        command = Step(step.name, plan.sandbox.wrap(step.argv))
        try:
            result.rcs[step.name], output = _run_one(command, plan.worktree, env, plan.runner)
            if step.name in EXIT_2_UNDECIDED and result.rcs[step.name] == 2:
                raise Undecidable("could not perform the check (exit 2)", output)
        except Undecidable as exc:
            result.undecided = f"{step.name}: {exc}"
            _record(result, step.name, exc.output, plan.log_dir)
            return
        _record(result, step.name, output, plan.log_dir)


def _run_gates(plan: _Plan, result: Result) -> list[str]:
    steps = plan.steps
    names = list(STEP_NAMES) if steps is None else [step.name for step in steps]
    try:
        ruff = lander_ruff()
    except Undecidable as exc:
        result.undecided = f"ruff: {exc}"
        return names
    if steps is None:
        try:
            steps = _real_steps(
                plan.worktree, plan.scratch, plan.paths, result.main, ruff, plan.trim
            )
        except Refused as exc:
            result.refused = str(exc)
            return names
    home = Path(tempfile.mkdtemp(prefix="home-", dir=plan.scratch))
    try:
        _run_steps(plan, steps, gate_env(plan.worktree, home, tools=[str(ruff.parent)]), result)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return names


def _unsafe_scratch(scratch_dir: Path | None) -> bool:
    places = (str(scratch_dir or tempfile.gettempdir()), os.environ.get("TMPDIR", ""))
    return any(char.isspace() for place in places for char in place)


def _sandbox_for(scratch: Path, sandbox: object) -> Sandbox | None:
    if isinstance(sandbox, Sandbox):
        return sandbox
    return (sandbox or detect_sandbox)(scratch)


def check(
    repo: Path,
    main: str,
    head: str,
    *,
    steps: Sequence[Step] | None = None,
    runner: Runner | None = None,
    ci_started: Callable[[str], CiRun | None] | None = None,
    scratch_dir: Path | None = None,
    step_timeout: float = STEP_TIMEOUT,
    log_dir: Path | None = None,
    sandbox: Sandbox | Callable[[Path], Sandbox | None] | None = None,
) -> Result:
    """Judge the landing of *head* onto *main* on its composed tree.

    Gates run only inside an OS sandbox (*sandbox*, else ``detect_sandbox``); with
    none the landing is undecided and no gate runs.
    """
    if runner is None:
        runner = functools.partial(run_step, timeout=min(step_timeout, STEP_TIMEOUT))
    started = time.monotonic()
    if _unsafe_scratch(scratch_dir):
        print(f"[x] {WHITESPACE}")
        return Result(main=main, head=head, blocked=WHITESPACE)
    if log_dir is not None and (reason := unsafe_log_dir(log_dir, scratch_dir)):
        print(f"[x] {reason}")
        return Result(main=main, head=head, undecided=reason)
    result = Result(
        main=git(repo, "rev-parse", f"{main}^{{commit}}"),
        head=git(repo, "rev-parse", f"{head}^{{commit}}"),
    )
    paths = landing_paths(repo, result.main, result.head)
    cited = (ci_started or green_ci_run)(result.head)
    result.stale = stale_ci(repo, result.main, result.head, paths, cited)
    tree = None if result.stale else merged_tree(repo, result.main, result.head)
    if tree is None:
        result.conflict = not result.stale
        result.wall = time.monotonic() - started
        return result
    result.tree = tree
    result.trimmed = ci_tree_equal(repo, result.head, tree, cited)
    if result.trimmed:
        print(result.trimmed)
    names: list[str] = []
    scratch = Path(tempfile.mkdtemp(prefix="apm-lander-", dir=scratch_dir))
    try:
        jail = _sandbox_for(scratch, sandbox)
        if jail is None:
            print(f"[x] {NO_SANDBOX}")
            result.undecided = NO_SANDBOX
        else:
            worktree = _composed_worktree(repo, tree, result.main, result.head, scratch)
            plan = _Plan(
                worktree, scratch, paths, steps, runner, jail, bool(result.trimmed), log_dir
            )
            try:
                names = _run_gates(plan, result)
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
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="write each step's output here (lander-owned; never a temp or scratch dir)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Print the summary line; exit 0 land, 1 red, 2 undecided, 3 unsafe scratch dir,
    4 fresh CI needed."""
    args = _parse_args(argv)
    repo = args.repo_root.resolve()
    wait_for_load()
    try:
        main_sha, head_sha = resolve(repo, args.pr, args.main, args.head)
        result = check(repo, main_sha, head_sha, scratch_dir=args.scratch_dir, log_dir=args.log_dir)
    except Undecidable as exc:
        print(f"[x] compose #{args.pr if args.pr is not None else '-'}: could not decide: {exc}")
        return 2
    report = result.report()
    if report:
        print(report)
    print(result.composed())
    print(result.summary(args.pr))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
