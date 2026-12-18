"""End-to-end contracts for the architecture linter's CLI entrypoint.

This module owns the only two expensive, full-catalog (all explicitly
registered groups and rules) linter invocations in the architecture-linter test
suite, each computed once via a module-scoped fixture and reused by every
assertion that needs it:

* `clean_shell_run` -- the argument-free shell wrapper plus one direct Python
  CLI invocation with `--metrics-json`, both against the real repository.
  The wrapper has no configuration surface; benchmarks retain the internal
  Python-only metrics option.
* `mutated_report` -- a filesystem copy of the real repository with two
  independent, real-content corruptions, linted via the Python `runner.run`
  API directly (not a subprocess, to avoid a second expensive full
  process). Proves the engine aggregates multiple diagnostics from one run
  and that the owner-guard-executes-exactly-once invariant still holds
  under content corruption.

Every other test here is deliberately cheap: CLI argument-surface checks
fail fast in argparse before any linting happens, the metrics-write-error
test uses a tiny synthetic repo with monkeypatched fake rule groups, and the
selected-rule-API check runs exactly one real rule instead of the full
catalog.
"""

from __future__ import annotations

import contextlib
import faulthandler
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

from scripts import lint_architecture_boundaries as cli
from scripts.architecture_linter import runner
from scripts.architecture_linter.diagnostics import render_violations_and_failures
from scripts.architecture_linter.inventory import EXCLUDED_ROOTS, build_inventory
from scripts.architecture_linter.models import Rule, RunReport
from scripts.architecture_linter.registry import load_registry

pytestmark = [
    # Two module-scoped fixtures below each pay for one expensive, full,
    # all-six-group lint of the real repository. `--dist loadgroup` (the
    # xdist scheduler this repo's sharded integration runs use) is the only
    # scheduler that honors `xdist_group`; without this marker, individual
    # tests here could be split across workers and each fixture would be
    # recomputed per worker, silently doubling this file's real cost.
    pytest.mark.xdist_group(name="architecture_linter_full_run"),
]

ROOT = Path(__file__).resolve().parents[2]
SHELL_SCRIPT = ROOT / "scripts" / "lint-architecture-boundaries.sh"
# The clean fixture's one full lint of the real repository (#6630) is guarded against a
# hang by CPU seconds, not wall seconds: a saturated shard starves the child of cores,
# which stretches its wall time but not its CPU time. Single runs still hit the old
# 360 s wall timeout on saturated shards (#6620, #6590, #6556, #6564, #6679). One full
# lint cost ~140 s of CPU on 2026-12-15 and ~260 s on 2026-12-17 as the owner rules
# grew; slower CI cores then crossed the old 480 s cap (SIGXCPU, no metrics.json). The
# CPU cap keeps ~3x headroom over today's cost and still kills a spinning linter; the
# wall cap only bounds a blocked one, well inside the shard step's 25 minutes.
_FULL_RUN_CPU_SECONDS = 780
_FULL_RUN_WALL_CAP = 900


# Each fixture's full lint gets its own measured faulthandler budget, not the shard-wide
# 600 s faulthandler_timeout (#7122). Measured on 2026-12-18 from the --durations setup
# times of 21 Integration shard runs (-n 4, --cov): mutated_report min 377 s, p50 545 s,
# p95 701 s, max 709 s (7 of 21 over 600 s); clean_shell_run min 291 s, p50 400 s, p95
# 535 s, max 536 s. Each budget is p95 x 1.25, rounded up. A run past its budget fails
# naming it, so a slower linter shows up as a named cost, never as a crashed worker.
_MUTATED_RUN_BUDGET_S = 876
_CLEAN_RUN_BUDGET_S = 670


# faulthandler stays as an emergency deadline past the budget: the watchdog below fails
# the fixture first, naming the budget, and the dump only covers a run it cannot stop.
_EMERGENCY_MARGIN_S = 120


class _OverBudget(BaseException):
    """Raised in the lint's thread at its budget; a BaseException, so no handler in the
    linter can swallow it."""


def _exit_on_timeout(config: pytest.Config) -> bool:
    """pytest's ``faulthandler_exit_on_timeout``; False where the option is not registered
    (older pytest, which ``pyproject.toml`` still allows)."""
    try:
        return bool(config.getini("faulthandler_exit_on_timeout"))
    except ValueError:
        return False


def _arm_emergency_deadline(config: pytest.Config, seconds: int) -> None:
    """Move this test's faulthandler dump past *seconds* when the shard's is sooner."""
    timeout = float(config.getini("faulthandler_timeout") or 0.0)
    if 0 < timeout < seconds:
        from _pytest.faulthandler import fault_handler_stderr_fd_key

        faulthandler.dump_traceback_later(
            seconds,
            file=config.stash[fault_handler_stderr_fd_key],
            exit=_exit_on_timeout(config),
        )


def _over_budget_failure(what: str, spent: float, budget: int) -> None:
    pytest.fail(
        f"{what} took {spent:.0f} s, over its {budget} s budget (#7122): re-measure "
        "the budget from CI durations or cut the full lint's work"
    )


@contextlib.contextmanager
def _full_run_budget(config: pytest.Config, budget: int, what: str) -> Iterator[None]:
    """Run one full lint within *budget*: a watchdog fails it, naming the budget, once
    the budget is spent (the worker lives on), and faulthandler only dumps past
    budget + margin. Where no alarm signal exists (Windows, a non-main thread) the
    budget is checked when the lint returns."""
    _arm_emergency_deadline(config, budget + _EMERGENCY_MARGIN_S)
    started = time.monotonic()
    alarm = hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
    previous = None
    if alarm:

        def _expired(_signum, _frame):
            raise _OverBudget

        previous = signal.signal(signal.SIGALRM, _expired)
        signal.setitimer(signal.ITIMER_REAL, budget)
    try:
        yield
    except _OverBudget:
        _over_budget_failure(what, time.monotonic() - started, budget)
    finally:
        if alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    spent = time.monotonic() - started
    if spent > budget:
        _over_budget_failure(what, spent, budget)


def _cpu_capped() -> None:
    """In the child: SIGXCPU (then SIGKILL) once it has spent its CPU budget.

    The wrapper execs Python in the same process, so the lint inherits the cap.
    """
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (_FULL_RUN_CPU_SECONDS, _FULL_RUN_CPU_SECONDS + 10))


_DIAGNOSTIC_LINE = re.compile(r"^\S+:\d+:\d+: \S+ .+$")
_METRICS_KEYS = (
    "ast_visits",
    "child_process_count",
    "excluded_root_count",
    "inventory_file_count",
    "max_parses_per_file",
    "max_reads_per_file",
    "parse_attempts",
    "parse_errors",
    "parse_successes",
    "peak_tree_index_nodes",
    "per_group_seconds",
    "read_attempts",
    "read_errors",
    "read_successes",
    "tree_index_builds",
    "tree_index_cache_hits",
    "max_tree_index_builds_per_file",
    "total_seconds",
)


class CleanShellRun(NamedTuple):
    result: subprocess.CompletedProcess[str]
    metrics_result: subprocess.CompletedProcess[str]
    metrics_path: Path
    metrics_text: str
    metrics: dict[str, object]
    inventory_before: tuple[str, ...]
    inventory_after: tuple[str, ...]
    python3_execs: int


def _python3_shim(shim_dir: Path, body: str) -> dict[str, str]:
    """Put a `python3` running *body* first on PATH; return that environment."""
    shim = shim_dir / "python3"
    shim.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="ascii")
    shim.chmod(0o755)
    return {**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"}


@pytest.fixture(scope="module")
def clean_shell_run(
    tmp_path_factory: pytest.TempPathFactory, pytestconfig: pytest.Config
) -> CleanShellRun:
    """Run the stable wrapper once against the real repo and keep its metrics.

    The wrapper accepts no arguments and always lints its own repository. The
    Python entrypoint keeps `--metrics-json` as an internal benchmark surface:
    a `python3` shim first on PATH appends it to the wrapper's own `exec`, so
    one full lint proves both contracts (a second full lint on a saturated
    shard ran past its cap, #6630).
    """
    metrics_path = tmp_path_factory.mktemp("clean-shell-metrics") / "metrics.json"
    shim_dir = tmp_path_factory.mktemp("python3-shim")
    execs = shim_dir / "execs.log"
    env = _python3_shim(
        shim_dir,
        f"printf 'x\\n' >> {shlex.quote(str(execs))}\n"
        f'exec {shlex.quote(sys.executable)} "$@" '
        f"--metrics-json {shlex.quote(str(metrics_path))}",
    )
    with _full_run_budget(pytestconfig, _CLEAN_RUN_BUDGET_S, "The clean full lint"):
        inventory_before = build_inventory(ROOT).files
        # subprocess.run kills the child when the budget's watchdog interrupts it.
        result = subprocess.run(
            ["bash", str(SHELL_SCRIPT)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
            timeout=_FULL_RUN_WALL_CAP,
            env=env,
            # Sets one rlimit in the child and takes no locks.
            preexec_fn=None if sys.platform == "win32" else _cpu_capped,
        )
        metrics_result = result
        # Snapshot the tree right after the run: tests on other xdist workers keep
        # creating files, so a re-walk minutes later can drift from the linted tree.
        inventory_after = build_inventory(ROOT).files
    metrics_text = metrics_path.read_text(encoding="ascii")
    metrics = json.loads(metrics_text)
    return CleanShellRun(
        result,
        metrics_result,
        metrics_path,
        metrics_text,
        metrics,
        inventory_before,
        inventory_after,
        len(execs.read_text(encoding="ascii").splitlines()) if execs.exists() else 0,
    )


class MutatedRun(NamedTuple):
    report: RunReport
    copy_root: Path
    corrupted_paths: tuple[str, ...]


@pytest.fixture(scope="module")
def mutated_report(
    tmp_path_factory: pytest.TempPathFactory, pytestconfig: pytest.Config
) -> MutatedRun:
    """Lint a corrupted copy of the real repo exactly once, via the Python API.

    Two independent, real, broadly-referenced source files are corrupted
    (one undecodable, one a syntax error) in a filesystem copy of the real
    repository -- never the actual working tree. This is the one "mutated
    full invocation" this suite budgets: it proves the engine aggregates
    many diagnostics from independent failures in a single run, and that
    doing so does not break the owner-guard-executes-exactly-once
    invariant (file-content corruption surfaces as violations, not as
    rules failing to run).
    """
    with _full_run_budget(pytestconfig, _MUTATED_RUN_BUDGET_S, "The mutated full lint"):
        copy_root = tmp_path_factory.mktemp("mutated-repo") / "repo"
        shutil.copytree(ROOT, copy_root, ignore=shutil.ignore_patterns(*EXCLUDED_ROOTS))

        console_path = copy_root / "src/apm_cli/utils/console.py"
        console_path.write_bytes(console_path.read_bytes() + b"\xff\xfe\x00corrupted-tail")

        package_path = copy_root / "src/apm_cli/models/apm_package.py"
        package_path.write_text(
            package_path.read_text(encoding="utf-8") + "\ndef _syntactically_broken(:\n    pass\n",
            encoding="utf-8",
        )

        report = runner.run(copy_root)
    corrupted = ("src/apm_cli/utils/console.py", "src/apm_cli/models/apm_package.py")
    return MutatedRun(report, copy_root, corrupted)


def test_a_full_lint_fixture_owns_its_faulthandler_budget(tmp_path: Path) -> None:
    """#7122: a full lint runs inside its own measured budget. A run that outlasts the
    budget (here a 60 s hang under a 2 s budget) fails at the budget, naming it, and the
    worker lives on to run the next test; the shard's 1 s faulthandler timer is moved
    past budget + margin, so it never dumps first. Control: a test with no budget dumps
    at the shard timeout."""
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        "import time\n"
        "from tests.integration.test_architecture_linter_entrypoint import (\n"
        "    _full_run_budget,\n"
        ")\n\n"
        "def test_hung_lint(pytestconfig):\n"
        "    with _full_run_budget(pytestconfig, 2, 'The probe lint'):\n"
        "        time.sleep(60)\n\n"
        "def test_worker_alive():\n"
        "    print('WORKER-ALIVE')\n\n"
        "def test_no_budget():\n"
        "    time.sleep(2.5)\n",
        encoding="ascii",
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    started = time.monotonic()
    done = subprocess.run(
        [
            *(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist"),
            *("-q", "-s", "-o", "faulthandler_timeout=1", "--rootdir", str(tmp_path)),
            str(probe),
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=50,
        env=env,
    )
    said = done.stdout + done.stderr
    assert time.monotonic() - started < 45, said
    assert done.returncode == 1, said
    assert "The probe lint took 2 s, over its 2 s budget (#7122)" in said, said
    assert "1 failed, 2 passed" in said, said
    assert "WORKER-ALIVE" in said, said
    assert "in test_no_budget" in said, said
    assert "in test_hung_lint" not in said, said


def test_an_unregistered_exit_on_timeout_option_reads_as_false() -> None:
    """#7122 review: pytest versions before ``faulthandler_exit_on_timeout`` raise
    ValueError from getini; the budget treats the option as off there."""

    class _OlderPytest:
        def getini(self, name: str) -> object:
            raise ValueError(f"unknown configuration value: {name!r}")

    class _NewerPytest:
        def getini(self, name: str) -> object:
            return True

    assert _exit_on_timeout(_OlderPytest()) is False  # type: ignore[arg-type]
    assert _exit_on_timeout(_NewerPytest()) is True  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Clean end-to-end shell wrapper smoke.
# ---------------------------------------------------------------------------


def test_clean_shell_wrapper_run_exits_zero_with_no_diagnostic_output(
    clean_shell_run: CleanShellRun,
) -> None:
    """A clean repository lints to a zero exit code and prints nothing.

    The shared run appends --metrics-json to the wrapper's exec: the wrapper
    still execs the linter exactly once, and its exit and output contract is
    unchanged while it writes the metrics document.
    """
    assert clean_shell_run.python3_execs == 1
    assert clean_shell_run.result.returncode == 0
    assert clean_shell_run.result.stdout == ""
    assert clean_shell_run.result.stderr == ""
    assert clean_shell_run.metrics_path.is_file()


def test_shell_wrapper_execs_the_linter_with_exactly_its_documented_argv(tmp_path: Path) -> None:
    """The unmodified wrapper, run from anywhere, execs `python3 <linter> --root <repo>` once.

    A recording `python3` captures the argv without running the full lint.
    """
    argv_log = tmp_path / "argv.log"
    env = _python3_shim(tmp_path, f"printf '%s\\n' \"$@\" >> {shlex.quote(str(argv_log))}\nexit 0")

    result = subprocess.run(
        ["bash", str(SHELL_SCRIPT)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr == ""
    assert argv_log.read_text(encoding="ascii").splitlines() == [
        str(ROOT / "scripts" / "lint_architecture_boundaries.py"),
        "--root",
        str(ROOT),
    ]


def test_shell_wrapper_rejects_all_arguments_without_running_linter(tmp_path: Path) -> None:
    """No caller can forward options or override the wrapper's canonical root."""
    metrics_path = tmp_path / "must-not-exist.json"

    result = subprocess.run(
        [
            "bash",
            str(SHELL_SCRIPT),
            "--root",
            str(tmp_path),
            "--metrics-json",
            str(metrics_path),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert "accepts no arguments" in result.stderr
    assert not metrics_path.exists()


def test_shell_wrapper_root_discovery_uses_only_bash_builtins() -> None:
    """Portable root discovery does not shell out before Python starts."""
    source = SHELL_SCRIPT.read_text(encoding="utf-8")

    assert "dirname" not in source
    assert "$(" not in source
    assert '"$@"' not in source


def test_clean_shell_wrapper_run_writes_a_metrics_json_artifact(
    clean_shell_run: CleanShellRun,
) -> None:
    """The direct Python benchmark surface writes metrics on a clean run."""
    assert clean_shell_run.metrics_result.returncode == 0
    assert clean_shell_run.metrics_result.stdout == ""
    assert clean_shell_run.metrics_result.stderr == ""
    assert clean_shell_run.metrics_path.is_file()
    assert clean_shell_run.metrics_text.endswith("\n")
    assert clean_shell_run.metrics_text.isascii()


# ---------------------------------------------------------------------------
# Metrics JSON schema, ordering, counts.
# ---------------------------------------------------------------------------


def test_metrics_json_has_the_exact_documented_schema(clean_shell_run: CleanShellRun) -> None:
    """The metrics document has exactly the documented top-level fields."""
    assert set(clean_shell_run.metrics) == set(_METRICS_KEYS)
    assert set(clean_shell_run.metrics["per_group_seconds"]) == set(runner.GROUP_MODULE_NAMES)


def test_metrics_json_text_is_canonically_sorted_and_indented(
    clean_shell_run: CleanShellRun,
) -> None:
    """The on-disk JSON is byte-identical to its own canonical re-encoding.

    `sort_keys=True` sorts nested mappings too, so `per_group_seconds`'s
    six group-name keys are alphabetized in the file, not in
    `GROUP_MODULE_NAMES` execution order.
    """
    canonical = (
        json.dumps(clean_shell_run.metrics, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    )
    assert clean_shell_run.metrics_text == canonical

    group_keys_in_file = list(clean_shell_run.metrics["per_group_seconds"])
    assert group_keys_in_file == sorted(group_keys_in_file)
    top_level_keys_in_file = list(clean_shell_run.metrics)
    assert top_level_keys_in_file == sorted(top_level_keys_in_file)


def test_metrics_json_counts_reflect_a_read_once_parse_once_clean_run(
    clean_shell_run: CleanShellRun,
) -> None:
    """Every count is sane, and no file was ever read or parsed more than once."""
    metrics = clean_shell_run.metrics
    before = set(clean_shell_run.inventory_before)
    after = set(clean_shell_run.inventory_after)

    assert metrics["inventory_file_count"] in {len(before), len(after)}, (
        f"linted {metrics['inventory_file_count']} files; tree changed during the run: "
        f"added {sorted(after - before)}, removed {sorted(before - after)}"
    )
    assert metrics["excluded_root_count"] == len(EXCLUDED_ROOTS) == 19
    assert metrics["read_errors"] == 0
    assert metrics["parse_errors"] == 0
    assert metrics["max_reads_per_file"] <= 1
    assert metrics["max_parses_per_file"] <= 1
    assert metrics["max_tree_index_builds_per_file"] <= 1
    assert metrics["read_attempts"] == metrics["read_successes"]
    assert metrics["parse_attempts"] == metrics["parse_successes"]
    assert metrics["child_process_count"] == 0
    assert metrics["total_seconds"] > 0
    assert metrics["ast_visits"] > 0
    assert metrics["tree_index_builds"] > 0
    assert metrics["peak_tree_index_nodes"] > 0


def test_metrics_write_error_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A metrics destination that cannot be written flips the exit code to 1.

    Uses a tiny synthetic repo and monkeypatched fake rule groups (not the
    real 103-rule catalog) so this stays fast: only the metrics-write step
    is under test here.
    """
    _write_synthetic_repo(tmp_path, ["only-guard"])
    ok_rule = Rule(
        id="only-rule",
        group="registry_delegation",
        guard_ids=("only-guard",),
        description="d",
        check=lambda provider: [],
    )
    monkeypatch.setattr(
        runner, "_GROUP_IMPORTS", _fake_group_imports({"registry_delegation": [ok_rule]})
    )
    metrics_target = tmp_path / "metrics_is_a_directory"
    metrics_target.mkdir()

    exit_code = cli.main(["--root", str(tmp_path), "--metrics-json", str(metrics_target)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "architecture-linter-failure" in captured.err
    assert "cannot write metrics JSON" in captured.err
    assert captured.err.isascii()


def test_missing_root_is_a_structured_failure_and_still_writes_metrics(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Inventory startup failures render without a traceback and keep metrics."""
    missing_root = tmp_path / "missing"
    metrics_path = tmp_path / "missing-root-metrics.json"

    exit_code = cli.main(["--root", str(missing_root), "--metrics-json", str(metrics_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == ""
    assert captured.out.startswith(
        "inventory:1:1: architecture-linter-failure root is not a directory:"
    )
    assert "Traceback" not in captured.out
    metrics = json.loads(metrics_path.read_text(encoding="ascii"))
    assert metrics["inventory_file_count"] == 0
    assert metrics["child_process_count"] == 0


# ---------------------------------------------------------------------------
# End-to-end aggregation mutation: >=2 diagnostics in one run.
# ---------------------------------------------------------------------------


def test_mutated_run_aggregates_at_least_two_diagnostics_from_independent_rules(
    mutated_report: MutatedRun,
) -> None:
    """Two independent real-content corruptions surface as >=2 diagnostics
    from more than one distinct rule, in a single run -- not just the first
    problem found."""
    report = mutated_report.report

    total_diagnostics = len(report.violations) + len(report.failures)
    assert total_diagnostics >= 2
    assert report.exit_code == 1

    distinct_rule_ids = {violation.rule_id for violation in report.violations}
    assert len(distinct_rule_ids) >= 2

    all_paths = {violation.path for violation in report.violations}
    all_failure_text = " ".join(failure.message for failure in report.failures)
    for corrupted_path in mutated_report.corrupted_paths:
        assert corrupted_path in all_paths or corrupted_path in all_failure_text


def test_mutated_run_still_executes_every_registered_owner_guard_exactly_once(
    mutated_report: MutatedRun,
) -> None:
    """Content corruption surfaces as violations, not as skipped rules: the
    guard invariant inspected from an actual full `RunReport` still holds."""
    report = mutated_report.report

    guard_hits: dict[str, int] = {}
    for group in report.group_results:
        for rule_result in group.rules:
            if rule_result.error is None:
                for guard_id in rule_result.guard_ids:
                    guard_hits[guard_id] = guard_hits.get(guard_id, 0) + 1

    inventory = build_inventory(mutated_report.copy_root)
    registry = load_registry(mutated_report.copy_root / ".apm/architecture/owners", inventory.files)
    registered_guard_ids = {guard for owner in registry.owners for guard in owner.guards}

    assert not any(failure.stage == "guard" for failure in report.failures)
    for guard_id in registered_guard_ids:
        assert guard_hits.get(guard_id) == 1


def test_mutated_run_still_reads_and_parses_each_file_at_most_once(
    mutated_report: MutatedRun,
) -> None:
    """Even with dozens of rules re-reading the same two corrupted files,
    the shared cache still reads/parses each file at most once."""
    metrics = mutated_report.report.metrics
    assert metrics.max_reads_per_file <= 1
    assert metrics.max_parses_per_file <= 1
    assert metrics.child_process_count == 0


def test_mutated_run_renders_as_deterministic_strict_ascii_diagnostics(
    mutated_report: MutatedRun,
) -> None:
    """The real aggregated findings still render as sorted, ASCII, Ruff-style
    `path:line:column: rule-id message` lines, regardless of input order."""
    report = mutated_report.report

    rendered = render_violations_and_failures(report.violations, report.failures)
    rendered_from_reversed = render_violations_and_failures(
        tuple(reversed(report.violations)), tuple(reversed(report.failures))
    )

    assert rendered != ""
    assert rendered == rendered_from_reversed
    assert rendered.isascii()
    lines = rendered.splitlines()
    assert all(_DIAGNOSTIC_LINE.match(line) for line in lines)
    violation_lines = lines[: len(report.violations)]
    assert violation_lines == sorted(violation_lines)


# ---------------------------------------------------------------------------
# No CLI rule-selection surface; the Python selected-rule API works instead.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "flag", ["--select", "--rule", "--rule-id", "--filter", "--only", "--rules"]
)
def test_cli_has_no_rule_selection_flag(flag: str) -> None:
    """Rule selection is a Python test API only, never a CLI surface."""
    with pytest.raises(SystemExit) as exc_info:
        cli._parse_args(["--root", ".", flag, "x"])
    assert exc_info.value.code == 2


def test_cli_accepts_only_root_and_metrics_json() -> None:
    """The documented CLI surface is `--root` and `--metrics-json`; the
    worker flags are internal and default to off."""
    minimal = cli._parse_args(["--root", "."])
    assert minimal.root == Path(".")
    assert minimal.metrics_json is None
    assert (minimal.workers, minimal.groups, minimal.report_json) == (None, None, None)

    with_metrics = cli._parse_args(["--root", ".", "--metrics-json", "out.json"])
    assert with_metrics.metrics_json == Path("out.json")

    with pytest.raises(SystemExit) as exc_info:
        cli._parse_args([])
    assert exc_info.value.code == 2


def test_python_selected_rule_api_selects_one_real_rule_with_no_cli_equivalent() -> None:
    """The Python-only selection capability that the CLI deliberately lacks
    still works, selecting exactly one registered semantic rule."""
    picked = "registry_delegation.diagnostic_ascii_owner"
    assert picked in {rule.id for rule in runner.registered_rules()}

    report = runner.run_selected_rules(ROOT, [picked])

    executed_ids = [
        rule_result.rule_id for group in report.group_results for rule_result in group.rules
    ]
    assert executed_ids == [picked]
    assert report.exit_code == 2


# ---------------------------------------------------------------------------
# Shared synthetic-repo helpers for the metrics-write-error test above.
# `run()`'s six group-module imports are monkeypatched with fake, trivial
# modules so this test never touches the real 103-rule catalog.
# ---------------------------------------------------------------------------


def _write_synthetic_repo(root: Path, guard_ids: list[str]) -> None:
    for name in ("src", "scripts", "tests", ".apm"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    owners_dir = root / ".apm" / "architecture" / "owners"
    owners_dir.mkdir(parents=True, exist_ok=True)
    owners = []
    for index, guard in enumerate(guard_ids):
        (root / "src" / f"guard_{index}.py").write_text("x = 1\n", encoding="utf-8")
        owners.append(
            {
                "id": f"fixture-owner-{index}",
                "decision": f"Fixture decision {index}",
                "owner": f"core/guard_{index}.py (FixtureOwner{index})",
                "selectors": [f"src/guard_{index}.py"],
                "guards": [guard],
            }
        )
    (owners_dir / "index.json").write_text(
        json.dumps({"version": 1, "shards": ["fixture.json"]}), encoding="utf-8"
    )
    (owners_dir / "fixture.json").write_text(
        json.dumps({"version": 1, "owners": owners}), encoding="utf-8"
    )


def _fake_group_imports(
    rules_by_group: dict[str, list[Rule]],
) -> tuple[tuple[str, types.ModuleType, None], ...]:
    entries = []
    for name in runner.GROUP_MODULE_NAMES:
        module = types.ModuleType("fake-group")
        module.RULES = tuple(rules_by_group.get(name, []))
        module.COLLECTORS = ()
        entries.append((name, module, None))
    return tuple(entries)
