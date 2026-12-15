"""Semantic contract for the PR-time Windows compatibility gate.

Regression coverage for microsoft/apm#2233: the Windows-only failure
class (CRLF text-mode writes, backslash path separators leaking into
diagnostics, bare "git" argv resolution, and the websockets.sync
shutdown race) was structurally invisible at PR time because ci.yml
was Linux-only for PR feedback and the full Windows matrix only runs
post-merge in build-release.yml. These tests pin the Windows job
that closes that gap.

Each shard runs its slice of the full Windows unit suite through
scripts/ci_selections.py (pinned by tests/quality/test_ci_topology.py,
#4115) and then its slice of the integration contract family. That
family is selected declaratively: `pytest -m windows_compat` over the
test files `python -m scripts.ci_sharding files` derives from
`tests/integration`, rather than enumerating test files in this workflow.
Adding a new Windows-relevant integration regression test therefore only
requires applying the `windows_compat` marker (see pyproject.toml
`[tool.pytest.ini_options].markers`) -- not editing ci.yml or this file.
These tests assert the *shape* of that contract (marker-scoped, bounded,
non-empty, required, non-duplicative) instead of pinning an exact file
list, so they do not need to change every time a test gains or loses the
marker.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from tests.workflow_contracts import (
    load_workflow,
    shell_commands,
    workflow_job,
    workflow_step,
)

ROOT = Path(__file__).resolve().parents[2]
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
MERGE_GATE_WORKFLOW = ROOT / ".github" / "workflows" / "merge-gate.yml"
_COLLECTION_ENV_BASELINE = os.environ.copy()

GATE_JOB = "windows-compat-gate"
GATE_CHECK_NAME = "Windows Compatibility Gate"
GATE_SHARD_JOBS = (
    "windows-compat-gate-1",
    "windows-compat-gate-2",
    "windows-compat-gate-3",
    "windows-compat-gate-4",
)
GATE_STEP = "Run cross-platform contract family"
SELECT_STEP = "Select shard test files"
SHARD_FILE_LIST = "shard-files.txt"
GATE_MARKER = "windows_compat"
GATE_DURATIONS = ".github/ci-durations/windows-compat.json"
_SHARD_VALUE_FLAGS = ("--shard-count", "--shard-index", "--shard-durations", "--out")

# Unit roots: the gate's unit step already runs them in full through
# scripts/ci_selections.py, so the contract-family step must not re-run them.
FULL_SUITE_ROOTS = ("tests/unit", "tests/test_console.py", "tests/red_team")


def _ci_workflow() -> dict:
    return load_workflow(CI_WORKFLOW)


def _merge_gate_workflow() -> dict:
    return load_workflow(MERGE_GATE_WORKFLOW)


def _expected_checks_env(merge_gate: dict) -> str:
    gate = workflow_job(merge_gate, "gate")
    wait_step = workflow_step(gate, "Wait for all required checks")
    expected_checks = wait_step["env"]["EXPECTED_CHECKS"]
    assert isinstance(expected_checks, str)
    return expected_checks


def _gate_step(ci: dict, job_id: str = GATE_SHARD_JOBS[0]) -> dict:
    return workflow_step(workflow_job(ci, job_id), GATE_STEP)


def _select_step(ci: dict, job_id: str = GATE_SHARD_JOBS[0]) -> dict:
    return workflow_step(workflow_job(ci, job_id), SELECT_STEP)


def _emitter_args(step: dict) -> list[str]:
    """Return the shard file-list emitter's arguments (after ``files``)."""
    matches = [command for command in shell_commands(step) if "scripts.ci_sharding" in command]
    assert len(matches) == 1, f"{SELECT_STEP!r} must run the shard file-list emitter once"
    command = matches[0]
    index = command.index("scripts.ci_sharding")
    assert command[index + 1 : index + 2] == ["files"], "the emitter must run its files mode"
    return command[index + 2 :]


def _gate_pytest_command(step: dict) -> list[str]:
    """Return the one shell command in the step that invokes pytest."""
    matches = [command for command in shell_commands(step) if "pytest" in command]
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one pytest invocation in step {step.get('name')!r}, "
            f"found {len(matches)}"
        )
    return matches[0]


def _gate_pytest_args(step: dict) -> list[str]:
    """Extract pytest's own CLI arguments (marker + roots), stripped of
    the `uv run --extra dev` invocation prefix and the `-v` verbosity
    flag (irrelevant to selection semantics, and it would otherwise
    leak into a --collect-only re-invocation)."""
    command = _gate_pytest_command(step)
    index = command.index("pytest")
    return [arg for arg in command[index + 1 :] if arg != "-v"]


# Flags that take a value as the following token -- needed to tell
# their VALUES apart from genuine positional test-path arguments when
# computing the selected root(s).
_VALUE_FLAGS = ("-p", "-m", *_SHARD_VALUE_FLAGS)


def _selection_args(args: list[str]) -> list[str]:
    """Drop the shard selector, leaving the family every shard partitions."""
    selection: list[str] = []
    skip_next = False
    for index, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg in _SHARD_VALUE_FLAGS or (
            arg == "-p" and args[index + 1 : index + 2] == ["scripts.ci_sharding"]
        ):
            skip_next = True
            continue
        selection.append(arg)
    return selection


def _positional_test_paths(args: list[str]) -> list[str]:
    """Return only the positional (non-flag, non-flag-value) arguments,
    i.e. the test paths/roots pytest will actually collect from."""
    positional: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _VALUE_FLAGS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        positional.append(arg)
    return positional


def _collect_gate_family(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Collect the gate family without plugins or Unix-only standard modules."""
    collection_env = _COLLECTION_ENV_BASELINE.copy()
    collection_env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pytest; "
            "sys.modules.update(dict.fromkeys(('pwd', 'fcntl', 'pty', 'termios'))); "
            "raise SystemExit(pytest.main(sys.argv[1:]))",
            "-p",
            "no:cacheprovider",
            "--collect-only",
            "--color=no",
            "-q",
            *args,
        ],
        cwd=ROOT,
        env=collection_env,
        capture_output=True,
        text=True,
        # Marker deselection follows full-root collection; allow for slow,
        # contended release runners, as the repository taxonomy guard does.
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize("shard", range(1, len(GATE_SHARD_JOBS) + 1))
def test_windows_compat_gate_runs_on_windows_with_bounded_timeout(shard: int) -> None:
    ci = _ci_workflow()
    job = workflow_job(ci, GATE_SHARD_JOBS[shard - 1])
    assert job["name"] == f"{GATE_CHECK_NAME} ({shard}/{len(GATE_SHARD_JOBS)})"
    assert job["runs-on"] == "windows-latest"
    assert job["env"] == {"SHARD": str(shard)}
    assert "if" not in job and "continue-on-error" not in job
    timeout = job.get("timeout-minutes")
    assert isinstance(timeout, int) and 0 < timeout <= 30, (
        f"Windows compatibility gate must declare a small, hard timeout, got {timeout!r}"
    )
    # Every shard runs the same steps; only SHARD selects its slice.
    assert job["steps"] == workflow_job(ci, GATE_SHARD_JOBS[0])["steps"]
    step = _gate_step(ci, GATE_SHARD_JOBS[shard - 1])
    # Runs even when the unit step failed, so one run reports both families.
    assert step["if"] == "${{ !cancelled() }}" and "continue-on-error" not in step


def test_windows_compat_gate_shards_partition_one_family() -> None:
    """Each shard runs only its own file list of one duration-weighted partition."""
    ci = _ci_workflow()
    args = _emitter_args(_select_step(ci))
    pairs = [args[index : index + 2] for index in range(len(args) - 1)]
    run_args = _gate_pytest_args(_gate_step(ci))
    assert _positional_test_paths(run_args) == [f"@{SHARD_FILE_LIST}"]
    assert not any(arg.startswith("--shard") for arg in run_args)
    assert _select_step(ci)["if"] == "${{ !cancelled() }}"
    for flag, value in (
        ("--shard-count", str(len(GATE_SHARD_JOBS))),
        ("--shard-index", "$env:SHARD"),
        ("--shard-durations", GATE_DURATIONS),
        ("--out", SHARD_FILE_LIST),
    ):
        assert args.count(flag) == 1 and [flag, value] in pairs, f"{flag} must be {value}"
    durations = json.loads((ROOT / GATE_DURATIONS).read_text(encoding="utf-8"))
    assert durations and all(isinstance(value, (int, float)) for value in durations.values())


def test_dashboard_node_tests_run_on_exactly_one_shard() -> None:
    job = workflow_job(_ci_workflow(), GATE_SHARD_JOBS[0])
    step = workflow_step(job, "Run contributor dashboard Node tests")
    assert step["if"] == "env.SHARD == '1'"


def _windows_gate_aggregate() -> dict:
    job = workflow_job(_ci_workflow(), GATE_JOB)
    assert job["name"] == GATE_CHECK_NAME
    assert job["needs"] == list(GATE_SHARD_JOBS)
    assert job["if"] == "always()"
    assert job["permissions"] == {}
    assert "continue-on-error" not in job
    assert len(job["steps"]) == 1
    step = job["steps"][0]
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"] == {
        f"SHARD_{index}_RESULT": "${{ needs." + job_id + ".result }}"
        for index, job_id in enumerate(GATE_SHARD_JOBS, 1)
    }
    return step


@pytest.mark.skipif(sys.platform == "win32", reason="executes the Linux aggregate with bash")
def test_windows_compat_gate_aggregate_requires_every_shard() -> None:
    """Missing, skipped, cancelled or failed shards all fail the required check."""
    step = _windows_gate_aggregate()
    names = tuple(step["env"])
    outcomes = ("success", "failure", "cancelled", "skipped", "", None)
    # Each uniform result set, then every single-shard fault.
    combinations = [(outcome,) * len(names) for outcome in outcomes]
    for index, outcome in itertools.product(range(len(names)), outcomes[1:]):
        combinations.append(tuple(outcome if i == index else "success" for i in range(len(names))))
    for values in combinations:
        env = {name: value for name, value in zip(names, values, strict=True) if value is not None}
        result = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={"PATH": os.environ["PATH"], **env},
        )
        assert (result.returncode == 0) == all(value == "success" for value in values), values


def test_legacy_windows_git_discovery_runs_real_consumer_contracts() -> None:
    """Python 3.11 must execute the native resolver and CLI marker family."""
    job = workflow_job(_ci_workflow(), "windows-git-discovery")
    assert job["runs-on"] == "windows-latest"
    assert job["strategy"]["matrix"]["python-version"] == ["3.11"]
    assert job["env"]["UV_PYTHON"] == "${{ matrix.python-version }}"
    assert job["strategy"]["fail-fast"] is False
    assert 0 < job["timeout-minutes"] <= 15
    assert job["permissions"] == {"contents": "read"}
    python_step = workflow_step(job, "Set up Python")
    assert python_step["with"]["python-version"] == "${{ matrix.python-version }}"
    dependency_step = workflow_step(job, "Install dependencies")
    assert "--python ${{ matrix.python-version }}" in dependency_step["run"]
    step = workflow_step(job, "Run trusted executable contracts")
    args = _gate_pytest_args(step)
    assert args[args.index("-m") + 1] == "trusted_executable"
    assert _positional_test_paths(args) == [
        "tests/unit/cache/test_git_env.py",
        "tests/integration/test_trusted_executable_discovery.py",
    ]
    assert "--frozen" in _gate_pytest_command(step)
    assert not job.get("continue-on-error", False)
    assert not step.get("continue-on-error", False)
    checkout = job["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    mutation_step = workflow_step(job, "Prove legacy PATHEXT regression")
    assert mutation_step["shell"] == "python"
    assert "assert result.returncode == 1" in mutation_step["run"]
    assert "source.write_bytes(original)" in mutation_step["run"]


def test_windows_compat_gate_selects_tests_via_registered_marker() -> None:
    """The gate must select tests declaratively via `-m windows_compat`,
    across unit and integration collection roots.

    This is the core anti-pattern guard: a future edit that reverts to
    a hardcoded file list (functionally equivalent to the old
    EXPECTED_TARGETS enumeration, just moved rather than removed) must
    fail this test.
    """
    step = _gate_step(_ci_workflow())
    args = _gate_pytest_args(step)

    assert "-m" in args, (
        f"{GATE_STEP!r} must select tests via a pytest -m marker expression, got args: {args!r}"
    )
    marker_index = args.index("-m")
    assert marker_index + 1 < len(args) and args[marker_index + 1] == GATE_MARKER, (
        f"{GATE_STEP!r} must select tests via `-m {GATE_MARKER}`, got: {args!r}"
    )
    emitter = _emitter_args(_select_step(_ci_workflow()))
    assert emitter[emitter.index("-m") + 1] == GATE_MARKER, (
        f"{SELECT_STEP!r} must choose files for the same `-m {GATE_MARKER}` selection"
    )


def test_windows_compat_gate_runs_over_narrowest_maintainable_root() -> None:
    """Discover marked contracts without a per-file integration allowlist."""
    ci = _ci_workflow()
    step = _gate_step(ci)
    assert _step_roots(step) == [f"@{SHARD_FILE_LIST}"]
    positional = _step_roots(_select_step(ci))
    expected = ["tests/integration"]
    assert positional == expected, (
        f"{GATE_STEP!r} must collect marked contracts from {expected!r}, got: {positional!r}"
    )
    assert step["env"]["APM_E2E_TESTS"] == "1"


def _step_roots(step: dict) -> list[str]:
    """Roots of the file-list emitter step, or the pytest step's own paths."""
    if any("scripts.ci_sharding" in command for command in shell_commands(step)):
        return _positional_test_paths(_emitter_args(step))
    return _positional_test_paths(_gate_pytest_args(step))


def _unit_roots_rerun(step: dict) -> set[str]:
    return set(FULL_SUITE_ROOTS) & set(_step_roots(step))


def test_windows_compat_gate_does_not_duplicate_full_suite() -> None:
    """The contract-family step must not re-run unit roots.

    The shard's unit step already runs the whole Windows unit suite;
    marked unit tests in this step would run twice per PR.
    """
    ci = _ci_workflow()
    step = _gate_step(ci)
    assert not _unit_roots_rerun(_select_step(ci)), (
        f"{SELECT_STEP!r} lists unit roots the Windows unit step already covers"
    )
    assert not _unit_roots_rerun(step), (
        f"{GATE_STEP!r} re-runs unit roots the Windows unit step already covers"
    )


def _assert_gate_family_collection(result: subprocess.CompletedProcess[str]) -> None:
    """Require live marker selection that does not select the entire collected suite."""
    assert result.returncode == 0, (
        f"collection failed for the gate's own declared invocation "
        f"(args={result.args!r}):\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    match = re.search(r"^(\d+)(?:/(\d+))?\s+tests?\s+collected\b", result.stdout, re.MULTILINE)
    assert match, f"could not parse a collected-test count from:\n{result.stdout}"
    selected = int(match.group(1))
    # Pytest omits the denominator when every collected test is selected.
    total = int(match.group(2)) if match.group(2) is not None else selected
    assert 0 < selected < total, (
        f"expected a non-empty {GATE_MARKER!r} strict subset, "
        f"got {selected} selected out of {total} collected tests"
    )


def test_windows_compat_gate_marker_selects_nonempty_subset() -> None:
    """Allow marked regressions to grow without duplicating the full collected suite.

    The workflow's root and timeout guards bound scope and runtime, not an
    arbitrary test-count ceiling that breaks when legitimate coverage grows.
    Unix-only imports must not fail collection before marker deselection.
    """
    step = _select_step(_ci_workflow())
    _assert_gate_family_collection(_collect_gate_family(_selection_args(_emitter_args(step))))


@pytest.mark.parametrize(
    "summary",
    [
        pytest.param("1/2 test collected\n", id="single-test"),
        pytest.param("351/1000 tests collected\n", id="former-ceiling"),
        pytest.param("1000/10000 tests collected\n", id="family-growth"),
        pytest.param(
            "tests/unit/test_example.py::test_summary[200 tests collected]\n"
            "351/1000 tests collected\n",
            id="ignore-node-id-text",
        ),
    ],
)
def test_gate_collection_accepts_growing_proper_subsets(summary: str) -> None:
    """Growth past the old ceiling is valid while marker selection stays narrower."""
    _assert_gate_family_collection(subprocess.CompletedProcess([], 0, summary, ""))


@pytest.mark.parametrize(
    ("summary", "returncode", "message"),
    [
        pytest.param("0/1000 tests collected\n", 0, "strict subset", id="empty-selection"),
        pytest.param("351 tests collected\n", 0, "strict subset", id="entire-suite"),
        pytest.param("351/351 tests collected\n", 0, "strict subset", id="equal-counts"),
        pytest.param("351/350 tests collected\n", 0, "strict subset", id="invalid-counts"),
        pytest.param("unexpected output\n", 0, "could not parse", id="missing-summary"),
        pytest.param(
            "tests/unit/test_example.py::test_summary[1/2 tests collected]\n",
            0,
            "could not parse",
            id="node-id-is-not-summary",
        ),
        pytest.param("no tests collected\n", 5, "collection failed", id="collection-failure"),
    ],
)
def test_gate_collection_rejects_invalid_selections(
    summary: str, returncode: int, message: str
) -> None:
    """Empty, unfiltered, malformed and failed collection cannot satisfy the gate."""
    with pytest.raises(AssertionError, match=message):
        _assert_gate_family_collection(subprocess.CompletedProcess([], returncode, summary, ""))


def test_nested_collection_preserves_environment_and_bounded_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep baseline environment isolation and a finite full-root collection budget."""
    expected_path = os.environ.get("PATH")
    captured_env: dict[str, str] | None = None

    def fake_run(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal captured_env
        env = kwargs.get("env")
        captured_env = env if isinstance(env, dict) else None
        assert kwargs["timeout"] == 300
        assert kwargs["cwd"] == ROOT
        assert kwargs["capture_output"] is True
        assert kwargs["check"] is False
        assert command[0] == sys.executable
        assert command[-3:] == ["-m", GATE_MARKER, "tests/unit"]
        return subprocess.CompletedProcess(
            command,
            returncode=0,
            stdout="1 test collected\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("PATH", raising=False)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "0")

    _collect_gate_family(["-m", GATE_MARKER, "tests/unit"])

    assert captured_env is not None
    assert captured_env.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == "1"
    assert captured_env.get("PATH") == expected_path


def test_nested_collection_timeout_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hung collector must still fail rather than skip or synthesize a passing result."""
    failure = subprocess.TimeoutExpired("pytest", 300, output="partial collection")

    def timed_out(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise failure

    monkeypatch.setattr(subprocess, "run", timed_out)
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        _collect_gate_family(["-m", GATE_MARKER, "tests/unit", "tests/integration"])
    assert exc.value is failure


@pytest.mark.parametrize(
    "expected_checks_key",
    (
        "pull_request",
        "merge_group",
    ),
)
def test_windows_compat_gate_is_required_in_both_gate_contexts(
    expected_checks_key: str,
) -> None:
    expected_checks = _expected_checks_env(_merge_gate_workflow())
    # Both ternary branches must list the gate -- Windows must gate
    # PR-time AND merge-queue-time, since build-release.yml's full
    # Windows matrix only runs post-merge.
    assert GATE_CHECK_NAME in expected_checks, (
        f"{GATE_CHECK_NAME!r} missing from merge-gate.yml EXPECTED_CHECKS "
        f"({expected_checks_key} context)"
    )


def test_windows_compat_gate_removal_breaks_required_check_contract() -> None:
    """Mutation-break proof: deleting the job must desync the contract."""
    ci = deepcopy(_ci_workflow())
    del ci["jobs"][GATE_JOB]

    with pytest.raises(AssertionError):
        workflow_job(ci, GATE_JOB)


def test_windows_compat_gate_check_name_removal_breaks_merge_gate_contract() -> None:
    """Mutation-break proof: removing the check name from EXPECTED_CHECKS
    must desync the required-checks contract."""
    merge_gate = deepcopy(_merge_gate_workflow())
    gate = workflow_job(merge_gate, "gate")
    wait_step = workflow_step(gate, "Wait for all required checks")
    wait_step["env"]["EXPECTED_CHECKS"] = wait_step["env"]["EXPECTED_CHECKS"].replace(
        GATE_CHECK_NAME + ",", ""
    )

    expected_checks = _expected_checks_env(merge_gate)
    assert GATE_CHECK_NAME not in expected_checks


def test_adding_unit_root_is_detected_as_full_suite_duplication() -> None:
    """Mutation-break proof: putting `tests/unit` back into the contract
    family (the pre-#4115 layout) must trip the duplication guard."""
    ci = deepcopy(_ci_workflow())
    step = _select_step(ci)
    step["run"] = step["run"].replace("tests/integration", "tests/unit tests/integration")

    assert _unit_roots_rerun(step) == {"tests/unit"}


def test_narrowing_root_below_windows_compat_root_breaks_contract() -> None:
    """Mutation-break proof: if the declared root no longer matches
    `tests/integration`, the narrowest-root contract test must fail."""
    ci = deepcopy(_ci_workflow())
    step = _select_step(ci)
    step["run"] = step["run"].replace("tests/integration", "tests/integration/scripts")

    positional = [arg for arg in _step_roots(step) if arg != GATE_MARKER]
    assert positional != ["tests/integration"], (
        "mutation setup sanity check failed -- root was not actually narrowed"
    )
