from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from itertools import pairwise, product
from pathlib import Path

import pytest

from scripts import ci_sharding
from scripts.test_file_inventory import is_test_module_path
from tests.quality.repository_python_inventory import (
    INVENTORY_CALLS,
    PythonModuleFacts,
    tracked_python_inventory,
)
from tests.workflow_contracts import (
    WorkflowNode,
    assert_exact_command,
    assert_unconditional,
    effective_env,
    expand_local_actions,
    load_action_steps,
    load_workflow,
    run_bash,
    shell_commands,
    shell_tokens,
    workflow_job,
    workflow_step,
)

pytest_plugins = ["pytester"]

RATCHET_TEST_SCOPE = "repository"

# setup-uv saves a cache only on pull_request ('auto' keeps merge_group
# restore-only); push, dispatch and workflow_call runs never save (S28).
UV_SAVE_ON_PR_ONLY = (
    "${{ (github.event_name == 'pull_request' || github.event_name == 'merge_group') "
    "&& 'auto' || 'false' }}"
)
REPO_ROOT = Path(__file__).resolve().parents[2]
RATCHET_JOB = "test-architecture"
RATCHET_CHECK = "Test Architecture Ratchets"
RATCHET_CONTRACT_JOB = "test-architecture-contracts"
RATCHET_SCALING_JOB = "test-architecture-scaling"
RATCHET_EQUIVALENCE_JOB = "test-architecture-equivalence"
RATCHET_EXECUTION_JOBS = (RATCHET_CONTRACT_JOB, RATCHET_SCALING_JOB, RATCHET_EQUIVALENCE_JOB)
# A job that hits its cap ends "cancelled", which hides the ratchet result.
RATCHET_TIMEOUT_MINUTES = {
    RATCHET_CONTRACT_JOB: 15,
    RATCHET_SCALING_JOB: 10,
    RATCHET_EQUIVALENCE_JOB: 10,
}
RATCHET_CONTRACT_WORKERS = ("-n", "4", "--dist", "loadgroup")
RATCHET_AGGREGATE_STEP = "Require the architecture contracts"
RATCHET_SCALING_CHECK = "Architecture Scaling (Linux)"
RATCHET_EQUIVALENCE_CHECK = "Architecture Equivalence (Linux)"
# The wall-clock ratios run alone in their job, one after another, never beside
# other work (#5804); the second is the Codex config round-trip (#6595).
ARCHITECTURE_SCALING_TARGETS = (
    "tests/perf/test_architecture_linter_scaling.py::"
    "test_ci_real_catalog_work_scales_below_fifteen_x_after_fixed_cost_subtraction",
    "tests/perf/test_codex_config_scaling.py",
    # The session-cache 2.2x wall-clock ratio stays off CI (timing asserts
    # flake); the deterministic parse-once guard gates the cache instead.
)
# The linter speed-ups' equivalence proofs (#5196): each filtered path reports
# exactly what the unfiltered one does on the real repository.
ARCHITECTURE_EQUIVALENCE_TARGETS = (
    "tests/perf/test_architecture_linter_scaling.py::"
    "test_binary_selection_prefilter_finds_what_every_detector_finds",
    "tests/perf/test_architecture_linter_scaling.py::"
    "test_definition_index_answers_every_real_query_like_the_direct_scan",
)
ALLOW_PROVISIONAL_KEY = "APM_ALLOW_PROVISIONAL_BASELINES"
DRAFT_PROVISIONAL_GUARD = (
    "${{ github.event_name == 'pull_request' && "
    "github.event.pull_request.draft == true && '1' || '0' }}"
)
REPOSITORY_SCOPE = "repository"
FIXTURE_SCOPE = "fixture"
REPOSITORY_ROOT = "tests/quality"
FIXTURE_ROOT = "tests/unit/scripts"
REQUIRED_SHARD_CHECKS = (
    "Build & Test Shard 1 (Linux)",
    "Build & Test Shard 2 (Linux)",
)
REQUIRED_SHARD_ROOTS = (
    "tests/unit",
    "tests/test_console.py",
    "tests/red_team",
    "tests/fixtures/policy",
)

# Lifecycle Smoke (Linux): the smallest stable hermetic subset of the real
# Consume/Produce/Govern lifecycle contracts, promoted to a PR-time required
# check. See ci.yml's lifecycle-smoke job comment for full rationale.
#
# The full marker family stays merge-group covered while the required release
# expression excludes explicitly merge-group-only contracts to remain bounded.
LIFECYCLE_SMOKE_JOB = "lifecycle-smoke"
# Sharded jobs write their shard's test files here first (#4120).
SHARD_SELECT_STEP = "Select shard test files"
SHARD_FILE_LIST = "shard-files.txt"
LIFECYCLE_SMOKE_SHARD_JOBS = (
    "lifecycle-smoke-shard-1",
    "lifecycle-smoke-shard-2",
    "lifecycle-smoke-shard-3",
    "lifecycle-smoke-shard-4",
    "lifecycle-smoke-shard-5",
    "lifecycle-smoke-shard-6",
    "lifecycle-smoke-shard-7",
    "lifecycle-smoke-shard-8",
    "lifecycle-smoke-shard-9",
    "lifecycle-smoke-shard-10",
    "lifecycle-smoke-shard-11",
)
LIFECYCLE_SMOKE_SHARDS = tuple(range(1, len(LIFECYCLE_SMOKE_SHARD_JOBS) + 1))
# The aggregate also requires the cross-shard GATE cell coverage check (#4031).
LIFECYCLE_SMOKE_GATE_COVERAGE_JOB = "gate-cell-coverage"
LIFECYCLE_SMOKE_AGGREGATE_NEEDS = (*LIFECYCLE_SMOKE_SHARD_JOBS, LIFECYCLE_SMOKE_GATE_COVERAGE_JOB)
LIFECYCLE_SMOKE_AGGREGATE_STEP = "Require every lifecycle shard"
LIFECYCLE_SMOKE_DURATIONS = ".github/ci-durations/lifecycle-smoke.json"
# Measured shard walls of real runs: the calibration the budget is checked against.
LIFECYCLE_SMOKE_WALLS = ".github/ci-durations/lifecycle-smoke-walls.json"
# More unmeasured selected modules than this makes the budget check meaningless.
LIFECYCLE_SMOKE_MAX_UNMEASURED = 0.10
LIFECYCLE_SMOKE_CHECK = "Lifecycle Smoke (Linux)"
LIFECYCLE_SMOKE_RUN_STEP = "Run required lifecycle smoke subset"
LIFECYCLE_SMOKE_TIMEOUT_MINUTES = 30
# A shard must expect to finish within this fraction of its cap (#4943): its pole plus
# the rest of its serial seconds over the MEASURED effective parallelism, plus the
# measured job overhead (scripts.ci_sharding.lifecycle_calibration).
LIFECYCLE_SMOKE_CAP_FRACTION = 0.6
LIFECYCLE_SMOKE_WORKERS = 4
LIFECYCLE_SMOKE_OVERHEAD_SECONDS = 75
LIFECYCLE_SMOKE_MARKER = "lifecycle_smoke"
# The lifecycle family core (#4093) runs beside the integration lifecycle modules.
LIFECYCLE_SMOKE_ROOTS = ("tests/integration", "tests/lifecycle")
LIFECYCLE_SMOKE_E2E_ENV = "APM_E2E_TESTS"
LIFECYCLE_SMOKE_E2E_VALUE = "1"
# The count budgets measure the installed build there; an editable apm fails them (#6346).
LIFECYCLE_SMOKE_BUDGETS_ENV = "APM_REQUIRE_COUNT_BUDGETS"
LIFECYCLE_SMOKE_FULL_EXPRESSION = "lifecycle_smoke"
LIFECYCLE_SMOKE_MERGE_GROUP_MARKER = "lifecycle_merge_group"
LIFECYCLE_SMOKE_REQUIRED_EXPRESSION = (
    f"{LIFECYCLE_SMOKE_FULL_EXPRESSION} and not {LIFECYCLE_SMOKE_MERGE_GROUP_MARKER}"
)
LIFECYCLE_MARKER_IMPLICATION_HOOK = "tests/conftest.py:pytest_collection_modifyitems"
MERGE_GROUP_INTEGRATION_WORKFLOW = REPO_ROOT / ".github/workflows/ci-integration.yml"
MERGE_GROUP_INTEGRATION_JOB = "integration-tests-shard"
MERGE_GROUP_INTEGRATION_STEP = "Run integration tests (sharded + parallelized)"
MERGE_GROUP_INTEGRATION_SCRIPT = REPO_ROOT / "scripts/test-integration.sh"
PYPROJECT = REPO_ROOT / "pyproject.toml"
FORBIDDEN_CREDENTIAL_ENV = ("GITHUB_APM_PAT", "ADO_APM_PAT", "GITHUB_TOKEN")
FORBIDDEN_NETWORK_ENV = ("APM_RUN_INTEGRATION_TESTS",)
# Covers the `${{ github.token }}` context alias, which does not contain any
# FORBIDDEN_CREDENTIAL_ENV substring but resolves to the same automatic token.
FORBIDDEN_CREDENTIAL_EXPRESSIONS = (*FORBIDDEN_CREDENTIAL_ENV, "github.token")


def _pytest_ini_markers() -> list[str]:
    """The registered marker declarations from
    [tool.pytest.ini_options].markers in pyproject.toml -- the single
    canonical place pytest markers are declared in this repo."""
    with PYPROJECT.open("rb") as handle:
        data = tomllib.load(handle)
    markers = data["tool"]["pytest"]["ini_options"]["markers"]
    assert isinstance(markers, list)
    return markers


def _run_steps(job: WorkflowNode) -> list[WorkflowNode]:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return []
    return [step for step in steps if isinstance(step, dict)]


RESULT_OUTCOMES = ("success", "failure", "cancelled", "skipped", "", None)


def _result_combinations(count: int) -> list[tuple[str | None, ...]]:
    """Every combination for two results; beyond that, each single fault and each uniform set."""
    if count <= 2:
        return list(product(RESULT_OUTCOMES, repeat=count))
    combinations = [(outcome,) * count for outcome in RESULT_OUTCOMES]
    for index in range(count):
        for outcome in RESULT_OUTCOMES[1:]:
            values: list[str | None] = ["success"] * count
            values[index] = outcome
            combinations.append(tuple(values))
    return combinations


def _assert_success_results(step: WorkflowNode, result_names: tuple[str, ...]) -> None:
    """Execute the real aggregate with failed, skipped and absent results."""
    for values in _result_combinations(len(result_names)):
        results = {
            name: value
            for name, value in zip(result_names, values, strict=True)
            if value is not None
        }
        result = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={"PATH": os.environ["PATH"], **results},
        )
        assert (result.returncode == 0) == all(value == "success" for value in values), (
            f"aggregate accepted invalid results: {values!r}"
        )


def _workflow_uv_environment_commands(
    root: Path,
) -> list[tuple[str, str, str, list[str], bool]]:
    """Collect project-environment commands and prior frozen-sync state."""
    commands: list[tuple[str, str, str, list[str], bool]] = []
    workflows_dir = root / ".github" / "workflows"
    workflow_paths = sorted([*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")])
    for workflow_path in workflow_paths:
        workflow = load_workflow(workflow_path)
        jobs = workflow.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_name, job in jobs.items():
            if not isinstance(job, dict):
                continue
            frozen_sync_seen = False
            for step in _run_steps(expand_local_actions(job, root)):
                step_name = str(step.get("name", "<unnamed>"))
                run = step.get("run")
                if not isinstance(run, str):
                    continue
                logical = run.replace("\\\n", " ")
                for line in logical.splitlines():
                    if not any(
                        command in line for command in ("uv sync", "uv run")
                    ) or line.lstrip().startswith("#"):
                        continue
                    try:
                        tokens = shlex.split(line, comments=True, posix=True)
                    except ValueError as exc:
                        location = f"{workflow_path.name}:{job_name}:{step_name}"
                        raise AssertionError(f"{location}: invalid shell line {line!r}") from exc
                    for index in range(len(tokens) - 1):
                        command = tokens[index : index + 2]
                        if command not in (["uv", "sync"], ["uv", "run"]):
                            continue
                        commands.append(
                            (
                                workflow_path.name,
                                str(job_name),
                                step_name,
                                tokens[index:],
                                frozen_sync_seen,
                            )
                        )
                        if command == ["uv", "sync"] and "--frozen" in tokens[index:]:
                            frozen_sync_seen = True
    return commands


def _pytest_targets(job: WorkflowNode) -> tuple[str, ...]:
    targets: list[str] = []
    for step in _run_steps(job):
        run = step.get("run")
        if not isinstance(run, str) or ("pytest" not in run and "scripts.ci_sharding" not in run):
            continue
        for tokens in shell_commands(step):
            if "pytest" in tokens:
                start = tokens.index("pytest") + 1
            elif "scripts.ci_sharding" in tokens and "files" in tokens:
                # A shard file-list emitter: its roots are the job's selection.
                start = tokens.index("files") + 1
            else:
                continue
            targets.extend(token for token in tokens[start:] if token.startswith("tests/"))
    return tuple(targets)


def _ratchet_test_inventory(
    python_inventory: dict[str, PythonModuleFacts],
) -> dict[str, str]:
    return {
        path: facts.ratchet_scope
        for path, facts in python_inventory.items()
        if is_test_module_path(path) and facts.ratchet_scope is not None
    }


def _assert_ci_provisional_guard(
    ci: WorkflowNode,
) -> None:
    jobs = ci["jobs"]
    assert isinstance(jobs, dict)
    bindings: list[tuple[str, str, object]] = []
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in _run_steps(job):
            env = step.get("env")
            if isinstance(env, dict) and ALLOW_PROVISIONAL_KEY in env:
                bindings.append(
                    (
                        job_name,
                        str(step.get("name", "")),
                        env[ALLOW_PROVISIONAL_KEY],
                    )
                )
            run = step.get("run")
            if isinstance(run, str):
                assert "--allow-provisional" not in run
                assert f"{ALLOW_PROVISIONAL_KEY}=1" not in run

    expected = [
        (
            RATCHET_CONTRACT_JOB,
            "Run ratchet contract tests",
            DRAFT_PROVISIONAL_GUARD,
        )
    ]
    assert bindings == expected


def _assert_ci_test_targets(
    ci: WorkflowNode,
    inventory: dict[str, str],
) -> None:
    repository_modules = {path for path, scope in inventory.items() if scope == REPOSITORY_SCOPE}
    fixture_modules = {path for path, scope in inventory.items() if scope == FIXTURE_SCOPE}
    _assert_ratchet_split(ci)
    ratchet = workflow_job(ci, RATCHET_CONTRACT_JOB)
    expected_ratchet_targets = Counter({path: 1 for path in repository_modules | fixture_modules})
    assert Counter(_pytest_targets(ratchet)) == expected_ratchet_targets
    assert _pytest_targets(workflow_job(ci, RATCHET_SCALING_JOB)) == ARCHITECTURE_SCALING_TARGETS
    assert (
        _pytest_targets(workflow_job(ci, RATCHET_EQUIVALENCE_JOB))
        == ARCHITECTURE_EQUIVALENCE_TARGETS
    )

    required_shard = workflow_job(ci, "build-and-test-shard")
    assert _pytest_targets(required_shard) == REQUIRED_SHARD_ROOTS


def _assert_ratchet_execution(ci: WorkflowNode, job_id: str) -> None:
    """Keep each execution's source, environment, selection and deadline."""
    job = workflow_job(ci, job_id)
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == RATCHET_TIMEOUT_MINUTES[job_id]
    assert job["permissions"] == {"contents": "read"}
    assert job.get("env", {}) == {}
    assert all(key not in job for key in ("if", "needs", "continue-on-error", "strategy"))
    steps = _run_steps(job)
    assert len(steps) == 5
    assert all("if" not in step and "continue-on-error" not in step for step in steps)
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[0].get("with", {}) == {}, "execute the current checked-out source"
    assert steps[1]["uses"].startswith("actions/setup-python@")
    assert steps[1]["with"] == {"python-version": "${{ env.PYTHON_VERSION }}"}
    assert ci["env"]["PYTHON_VERSION"] == "3.12"
    assert steps[2]["uses"].startswith("astral-sh/setup-uv@")
    assert steps[2]["with"] == {"enable-cache": True, "save-cache": UV_SAVE_ON_PR_ONLY}
    assert list(shell_commands(steps[3])) == [["uv", "sync", "--frozen", "--extra", "dev"]]
    assert all(step.get("env", {}) == {} for step in steps[:4])
    prefix = ["uv", "run", "--frozen", "--extra", "dev", "pytest", "-p", "no:cacheprovider", "-q"]
    if job_id == RATCHET_CONTRACT_JOB:
        # Four bounded workers keep the serial contracts under the 15-minute cap;
        # loadgroup keeps xdist_group serialization.
        expected_command = [*prefix, *RATCHET_CONTRACT_WORKERS, *_pytest_targets(job)]
        expected_env = {ALLOW_PROVISIONAL_KEY: DRAFT_PROVISIONAL_GUARD}
    else:
        assert job_id in (RATCHET_SCALING_JOB, RATCHET_EQUIVALENCE_JOB)
        targets = (
            ARCHITECTURE_SCALING_TARGETS
            if job_id == RATCHET_SCALING_JOB
            else ARCHITECTURE_EQUIVALENCE_TARGETS
        )
        expected_command = [*prefix, "-m", "benchmark", *targets]
        expected_env = {"PYTEST_PERF": "1"}
    assert list(shell_commands(steps[4])) == [expected_command]
    assert steps[4].get("env", {}) == expected_env


def _assert_ratchet_split(ci: WorkflowNode) -> None:
    """The required aggregate gates only the contracts; scaling stays separate.

    The wall-clock scaling ratio is a non-required signal (timing asserts
    flake), so the required aggregate must not depend on its result.
    """
    aggregate = workflow_job(ci, RATCHET_JOB)
    assert aggregate.get("needs") == [RATCHET_CONTRACT_JOB], (
        "the required ratchet aggregate must depend only on the contracts job"
    )
    assert aggregate["name"] == RATCHET_CHECK
    assert aggregate["if"] == "always()"
    assert aggregate["permissions"] == {}
    assert "continue-on-error" not in aggregate
    assert len(aggregate["steps"]) == 1
    step = workflow_step(aggregate, RATCHET_AGGREGATE_STEP)
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"] == {
        "CONTRACT_RESULT": "${{ needs.test-architecture-contracts.result }}",
    }
    assert RATCHET_SCALING_JOB not in str(aggregate), "the aggregate must not read scaling"
    assert RATCHET_EQUIVALENCE_JOB not in str(aggregate), "the aggregate must not read equivalence"
    _assert_success_results(step, ("CONTRACT_RESULT",))
    for job_id in RATCHET_EXECUTION_JOBS:
        _assert_ratchet_execution(ci, job_id)


def _assert_topology(root: Path, inventory: dict[str, str]) -> None:
    repository_modules = {path for path, scope in inventory.items() if scope == REPOSITORY_SCOPE}
    fixture_modules = {path for path, scope in inventory.items() if scope == FIXTURE_SCOPE}
    unknown_scopes = {
        path: scope
        for path, scope in inventory.items()
        if scope not in {REPOSITORY_SCOPE, FIXTURE_SCOPE}
    }
    assert unknown_scopes == {}
    assert repository_modules
    assert all(path.startswith(f"{REPOSITORY_ROOT}/") for path in repository_modules), (
        f"repository-state ratchet tests must live under {REPOSITORY_ROOT}: "
        f"{sorted(repository_modules)}"
    )
    assert fixture_modules
    assert all(path.startswith(f"{FIXTURE_ROOT}/") for path in fixture_modules), (
        f"fixture-only ratchet tests must live under {FIXTURE_ROOT}: {sorted(fixture_modules)}"
    )

    workflows = root / ".github" / "workflows"
    ci = load_workflow(workflows / "ci.yml")
    ratchet = workflow_job(ci, RATCHET_JOB)
    assert ratchet["name"] == RATCHET_CHECK
    _assert_ci_test_targets(ci, inventory)

    merge_gate = load_workflow(workflows / "merge-gate.yml")
    gate = workflow_job(merge_gate, "gate")
    wait_step = workflow_step(gate, "Wait for all required checks")
    expected_checks = wait_step["env"]["EXPECTED_CHECKS"]
    assert isinstance(expected_checks, str)
    contexts = _expected_checks(merge_gate)
    for context, names in contexts.items():
        assert RATCHET_CHECK in names, f"{RATCHET_CHECK} must gate {context}"
    for required_check in REQUIRED_SHARD_CHECKS:
        assert required_check in expected_checks

    ratchet_callers: list[tuple[str, str]] = []
    for workflow_path in sorted(workflows.glob("*.yml")):
        workflow = load_workflow(workflow_path)
        workflow_jobs = workflow.get("jobs")
        if not isinstance(workflow_jobs, dict):
            continue
        for job_name, job in workflow_jobs.items():
            if not isinstance(job, dict):
                continue
            if repository_modules.intersection(_pytest_targets(job)):
                ratchet_callers.append((workflow_path.name, job_name))
    assert ratchet_callers == [
        ("ci.yml", RATCHET_CONTRACT_JOB),
        (MERGE_TRAIN_WORKFLOW, TRAIN_GUARD_JOB),
    ]
    _assert_main_push_ratchets(load_workflow(workflows / MAIN_PUSH_GATE_WORKFLOW), ci, inventory)
    _assert_train_guard_ratchets(load_workflow(workflows / MERGE_TRAIN_WORKFLOW), ci, root)


def _assert_main_push_ratchets(
    main_push: WorkflowNode, ci: WorkflowNode, inventory: dict[str, str]
) -> None:
    """Every push to main runs the canonical ratchet job through Tier 1.

    The main push aggregate must require Tier 1, including its ratchet verdict,
    without a second copy of the contract suite or provisional baselines.
    """
    assert main_push["on"] == {"push": {"branches": ["main"]}, "workflow_dispatch": None}
    tier1 = workflow_job(main_push, "tier1")
    assert tier1["uses"] == "./.github/workflows/ci.yml"
    assert all(key not in tier1 for key in ("if", "continue-on-error"))
    assert "workflow_call" in ci["on"]
    _assert_ci_test_targets(ci, inventory)
    _assert_ci_provisional_guard(ci)
    gate = workflow_job(main_push, MAIN_PUSH_GATE_JOB)
    assert "tier1" in gate["needs"]
    assert gate["if"] == "always()" and "continue-on-error" not in gate
    step = workflow_step(gate, MAIN_PUSH_GATE_STEP)
    assert step["env"]["TIER1_RESULT"] == "${{ needs.tier1.result }}"
    _assert_success_results(step, tuple(step["env"]))


@pytest.fixture(scope="module")
def repository_inventory(
    repository_python_inventory: dict[str, PythonModuleFacts],
) -> dict[str, str]:
    return _ratchet_test_inventory(repository_python_inventory)


def test_test_architecture_ratchets_are_required_in_every_context(
    repository_inventory: dict[str, str],
) -> None:
    _assert_topology(REPO_ROOT, repository_inventory)


def test_repository_ratchet_inventory_is_collected_once(
    repository_inventory: dict[str, str],
) -> None:
    assert repository_inventory
    assert INVENTORY_CALLS[REPO_ROOT.resolve()] == 1


def test_provisional_ci_opt_in_is_draft_guarded() -> None:
    ci = load_workflow(REPO_ROOT / ".github" / "workflows" / "ci.yml")
    _assert_ci_provisional_guard(ci)


def test_ratchet_executions_are_separate_and_bounded() -> None:
    """Both original workloads retain independent, pinned execution caps."""
    _assert_ratchet_split(load_workflow(REPO_ROOT / ".github" / "workflows" / "ci.yml"))


def test_first_party_workflow_uv_environments_are_frozen() -> None:
    """The committed lockfile governs every GitHub Actions environment."""
    commands = _workflow_uv_environment_commands(REPO_ROOT)
    assert commands
    unfrozen_syncs = [
        f"{workflow}:{job}:{step}: {' '.join(tokens)}"
        for workflow, job, step, tokens, _frozen_sync_seen in commands
        if tokens[:2] == ["uv", "sync"] and "--frozen" not in tokens
    ]
    implicit_unfrozen_runs = [
        f"{workflow}:{job}:{step}: {' '.join(tokens)}"
        for workflow, job, step, tokens, frozen_sync_seen in commands
        if tokens[:2] == ["uv", "run"] and "--frozen" not in tokens and not frozen_sync_seen
    ]
    violations = unfrozen_syncs + implicit_unfrozen_runs
    assert violations == [], "unfrozen first-party workflow environments:\n" + (
        "\n".join(violations)
    )


def test_workflow_sync_guard_reports_invalid_shell_line(tmp_path: Path) -> None:
    """Malformed candidate commands identify their workflow location."""
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "broken.yml").write_text(
        "jobs:\n"
        "  test:\n"
        "    steps:\n"
        "      - name: Broken sync\n"
        "        run: 'uv sync \"unterminated'\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AssertionError,
        match=r"broken\.yml:test:Broken sync: invalid shell line",
    ):
        _workflow_uv_environment_commands(tmp_path)


def test_relocated_repository_contract_fails_topology(tmp_path: Path) -> None:
    source = REPO_ROOT / "tests" / "quality" / "test_quality_baselines.py"
    relocated = tmp_path / "tests" / "unit" / "example_test.py"
    relocated.parent.mkdir(parents=True)
    relocated.write_text(
        source.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "tests"], check=True)
    temp_inventory = _ratchet_test_inventory(tracked_python_inventory(tmp_path))

    with pytest.raises(
        AssertionError,
        match="repository-state ratchet tests must live under tests/quality",
    ):
        _assert_topology(
            tmp_path,
            temp_inventory,
        )


def test_relocated_fixture_contract_fails_topology(tmp_path: Path) -> None:
    source = REPO_ROOT / "tests" / "unit" / "scripts" / "test_check_test_assertions.py"
    relocated = tmp_path / "tests" / "quality" / "example_test.py"
    relocated.parent.mkdir(parents=True)
    relocated.write_text(
        source.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    repository_contract = tmp_path / "tests" / "quality" / "test_repository.py"
    repository_contract.write_text(
        'RATCHET_TEST_SCOPE = "repository"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "tests"], check=True)
    temp_inventory = _ratchet_test_inventory(tracked_python_inventory(tmp_path))

    with pytest.raises(
        AssertionError,
        match="fixture-only ratchet tests must live under tests/unit/scripts",
    ):
        _assert_topology(
            tmp_path,
            temp_inventory,
        )


@pytest.fixture
def provisional_ci() -> WorkflowNode:
    return deepcopy(load_workflow(REPO_ROOT / ".github" / "workflows" / "ci.yml"))


def _ratchet_step(ci: WorkflowNode) -> WorkflowNode:
    return workflow_step(
        workflow_job(ci, RATCHET_CONTRACT_JOB),
        "Run ratchet contract tests",
    )


def test_unconditional_provisional_opt_in_fails(
    provisional_ci: WorkflowNode,
) -> None:
    _ratchet_step(provisional_ci)["env"][ALLOW_PROVISIONAL_KEY] = "1"

    with pytest.raises(AssertionError):
        _assert_ci_provisional_guard(provisional_ci)


def test_required_shard_provisional_opt_in_fails(
    provisional_ci: WorkflowNode,
) -> None:
    shard_step = _run_steps(workflow_job(provisional_ci, "build-and-test-shard"))[0]
    shard_step["env"] = {ALLOW_PROVISIONAL_KEY: DRAFT_PROVISIONAL_GUARD}

    with pytest.raises(AssertionError):
        _assert_ci_provisional_guard(provisional_ci)


def test_non_draft_provisional_condition_fails(
    provisional_ci: WorkflowNode,
) -> None:
    _ratchet_step(provisional_ci)["env"][ALLOW_PROVISIONAL_KEY] = (
        "${{ github.event_name == 'pull_request' && "
        "github.event.pull_request.draft == false && '1' || '0' }}"
    )

    with pytest.raises(AssertionError):
        _assert_ci_provisional_guard(provisional_ci)


def test_merge_group_provisional_acceptance_fails(
    provisional_ci: WorkflowNode,
) -> None:
    _ratchet_step(provisional_ci)["env"][ALLOW_PROVISIONAL_KEY] = (
        "${{ github.event_name == 'merge_group' && '1' || '0' }}"
    )

    with pytest.raises(AssertionError):
        _assert_ci_provisional_guard(provisional_ci)


def test_duplicate_ratchet_target_fails(
    provisional_ci: WorkflowNode,
    repository_inventory: dict[str, str],
) -> None:
    step = _ratchet_step(provisional_ci)
    target = "tests/quality/test_quality_baselines.py"
    step["run"] = step["run"].replace(target, f"{target} {target}")

    with pytest.raises(AssertionError):
        _assert_ci_test_targets(
            provisional_ci,
            repository_inventory,
        )


@pytest.mark.parametrize("job_id", RATCHET_EXECUTION_JOBS)
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeout-minutes", -1),
        ("timeout-minutes", 1),
        ("runs-on", "ubuntu-latest"),
        ("permissions", {"contents": "write"}),
        ("if", "false"),
        ("continue-on-error", True),
    ],
)
def test_ratchet_execution_job_drift_fails(
    provisional_ci: WorkflowNode, job_id: str, field: str, value: object
) -> None:
    if field == "timeout-minutes":
        value = RATCHET_TIMEOUT_MINUTES[job_id] + value
    workflow_job(provisional_ci, job_id)[field] = value
    with pytest.raises(AssertionError):
        _assert_ratchet_split(provisional_ci)


@pytest.mark.parametrize("job_id", RATCHET_EXECUTION_JOBS)
@pytest.mark.parametrize(
    "mutation", ["source", "python", "dependencies", "environment", "selection"]
)
def test_ratchet_execution_step_drift_fails(
    provisional_ci: WorkflowNode, job_id: str, mutation: str
) -> None:
    steps = _run_steps(workflow_job(provisional_ci, job_id))
    if mutation == "source":
        steps[0]["with"] = {"ref": "main"}
    elif mutation == "python":
        steps[1]["with"]["python-version"] = "3.11"
    elif mutation == "dependencies":
        steps[3]["run"] = "uv sync --extra dev"
    elif mutation == "environment":
        steps[4]["env"] = {}
    else:
        steps[4]["run"] += " -k false"
    with pytest.raises(AssertionError):
        _assert_ratchet_split(provisional_ci)


def _main_push_and_ci() -> tuple[WorkflowNode, WorkflowNode]:
    workflows = REPO_ROOT / ".github" / "workflows"
    return (
        load_workflow(workflows / MAIN_PUSH_GATE_WORKFLOW),
        load_workflow(workflows / "ci.yml"),
    )


def test_main_push_reruns_the_ratchet_contracts(
    repository_inventory: dict[str, str],
) -> None:
    _assert_main_push_ratchets(*_main_push_and_ci(), repository_inventory)


@pytest.mark.parametrize(
    "mutation", ["trigger", "selection", "provisional", "skip", "drop-tier1", "soften-gate"]
)
def test_main_push_ratchet_drift_fails(mutation: str, repository_inventory: dict[str, str]) -> None:
    main_push, ci = _main_push_and_ci()
    job = workflow_job(ci, RATCHET_CONTRACT_JOB)
    if mutation == "trigger":
        main_push["on"] = {"pull_request": {"branches": ["main"]}}
    elif mutation == "selection":
        job["steps"][4]["run"] = job["steps"][4]["run"].replace(
            "tests/quality/test_test_taxonomy.py", ""
        )
    elif mutation == "provisional":
        job["steps"][4]["env"] = {ALLOW_PROVISIONAL_KEY: "1"}
    elif mutation == "skip":
        main_push["jobs"]["tier1"]["if"] = "false"
    elif mutation == "drop-tier1":
        main_push["jobs"][MAIN_PUSH_GATE_JOB]["needs"].remove("tier1")
    else:
        main_push["jobs"][MAIN_PUSH_GATE_JOB]["continue-on-error"] = True
    with pytest.raises(AssertionError):
        _assert_main_push_ratchets(main_push, ci, repository_inventory)


@pytest.mark.parametrize("job_id", RATCHET_EXECUTION_JOBS)
@pytest.mark.parametrize("field", ["if", "continue-on-error"])
def test_ratchet_execution_step_cannot_skip_or_suppress(
    provisional_ci: WorkflowNode, job_id: str, field: str
) -> None:
    _run_steps(workflow_job(provisional_ci, job_id))[-1][field] = "false" if field == "if" else True
    with pytest.raises(AssertionError):
        _assert_ratchet_split(provisional_ci)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("needs", []),
        ("needs", [RATCHET_SCALING_JOB]),
        ("needs", [RATCHET_CONTRACT_JOB, RATCHET_SCALING_JOB]),
        ("if", "success()"),
        ("name", "Renamed ratchet signal"),
        ("continue-on-error", True),
    ],
)
def test_ratchet_aggregate_topology_drift_fails(
    provisional_ci: WorkflowNode, field: str, value: object
) -> None:
    workflow_job(provisional_ci, RATCHET_JOB)[field] = value
    with pytest.raises(AssertionError):
        _assert_ratchet_split(provisional_ci)


def test_ratchet_aggregate_cannot_ignore_the_contracts(provisional_ci: WorkflowNode) -> None:
    step = workflow_step(workflow_job(provisional_ci, RATCHET_JOB), RATCHET_AGGREGATE_STEP)
    step["run"] = step["run"].replace('[ "$CONTRACT_RESULT" != success ]', "false")
    with pytest.raises(AssertionError, match="invalid results"):
        _assert_ratchet_split(provisional_ci)


def test_ratchet_aggregate_reading_the_scaling_result_fails(provisional_ci: WorkflowNode) -> None:
    """Negative control: gating the required aggregate on the timing ratio fails."""
    step = workflow_step(workflow_job(provisional_ci, RATCHET_JOB), RATCHET_AGGREGATE_STEP)
    step["env"]["SCALING_RESULT"] = "${{ needs.test-architecture-scaling.result }}"
    step["run"] = step["run"].replace(
        '[ "$CONTRACT_RESULT" != success ]',
        '[ "$CONTRACT_RESULT" != success ] || [ "$SCALING_RESULT" != success ]',
    )
    with pytest.raises(AssertionError):
        _assert_ratchet_split(provisional_ci)


def test_architecture_scaling_is_never_required() -> None:
    merge_gate = load_workflow(REPO_ROOT / ".github" / "workflows" / "merge-gate.yml")
    for context, names in _expected_checks(merge_gate).items():
        assert RATCHET_SCALING_CHECK not in names, f"{RATCHET_SCALING_CHECK} gates {context}"
        assert RATCHET_EQUIVALENCE_CHECK not in names, (
            f"{RATCHET_EQUIVALENCE_CHECK} gates {context}"
        )


def test_ratchet_aggregate_cannot_suppress_failure(provisional_ci: WorkflowNode) -> None:
    step = workflow_step(workflow_job(provisional_ci, RATCHET_JOB), RATCHET_AGGREGATE_STEP)
    step["run"] = step["run"].replace("exit 1", ":")
    with pytest.raises(AssertionError, match="invalid results"):
        _assert_ratchet_split(provisional_ci)


# Windows units on pull requests (#4115, PERF-H2). Every required Windows
# gate shard runs its slice of the Windows unit suite through the
# ci-validation-topology owner (scripts/ci_selections.py), the same selection
# main push runs, plus its slice of the windows_compat integration family.
# No Windows job may spell a unit-suite run of its own.
WINDOWS_GATE_SHARD_JOBS = (
    "windows-compat-gate-1",
    "windows-compat-gate-2",
    "windows-compat-gate-3",
    "windows-compat-gate-4",
)
WINDOWS_UNIT_STEP = "Run Windows unit suite"
WINDOWS_COMPAT_STEP = "Run cross-platform contract family"
WINDOWS_FULL_UNIT_STEP = "Run unit tests (Windows diagnostics)"
WINDOWS_UNIT_OWNER = ("python", "-m", "scripts.ci_selections", "windows-unit")
WINDOWS_UNIT_ROOTS = ("tests/unit", "tests/test_console.py")
_PYTEST_VALUE_FLAGS = ("-p", "-m", "-n", "--dist", "--shard-count", "--shard-index")


def _owner_tail(command: Sequence[str]) -> list[str] | None:
    """Arguments after the owner invocation, or None when the command bypasses it."""
    width = len(WINDOWS_UNIT_OWNER)
    for index in range(len(command) - width + 1):
        if tuple(command[index : index + width]) == WINDOWS_UNIT_OWNER:
            return list(command[index + width :])
    return None


def _pytest_roots(command: Sequence[str]) -> list[str]:
    """Positional test paths of a pytest command (flag values excluded)."""
    if not any(token.endswith("pytest") for token in command):
        return []
    tokens = list(command)
    start = max(i for i, token in enumerate(tokens) if token.endswith("pytest")) + 1
    roots: list[str] = []
    skip = False
    for token in tokens[start:]:
        if skip:
            skip = False
        elif token in _PYTEST_VALUE_FLAGS or token.startswith("--shard-durations"):
            skip = "=" not in token
        elif not token.startswith("-"):
            roots.append(token)
    return roots


def _is_windows_job(job: WorkflowNode) -> bool:
    include = job.get("strategy", {}).get("matrix", {}).get("include", [])
    return "windows" in str(job.get("runs-on", "")) or any(
        isinstance(row, dict) and "windows" in str(row.get("os", "")) for row in include
    )


def _test_commands(step: WorkflowNode) -> list[list[str]]:
    """Tokenize the step's pytest and owner lines; other shell lines may be PowerShell."""
    commands: list[list[str]] = []
    for line in str(step.get("run", "")).replace("\\\n", " ").splitlines():
        if "pytest" not in line and "scripts.ci_selections" not in line:
            continue
        try:
            commands.append(shlex.split(line, comments=True, posix=True))
        except ValueError:
            commands.append(line.split())
    return commands


def _windows_unit_runs(job: WorkflowNode) -> list[tuple[WorkflowNode, list[str]]]:
    """Every step command that runs the unit suite on Windows, owner-routed or not."""
    runs: list[tuple[WorkflowNode, list[str]]] = []
    for step in _run_steps(job):
        if "run" not in step or "matrix.platform != 'windows'" in str(step.get("if", "")):
            continue
        for command in _test_commands(step):
            roots = _pytest_roots(command)
            if _owner_tail(command) is not None or set(roots) & set(WINDOWS_UNIT_ROOTS):
                runs.append((step, command))
    return runs


def _assert_windows_units_route_through_owner(workflow: WorkflowNode, label: str) -> None:
    for job_id, job in workflow["jobs"].items():
        if not _is_windows_job(job):
            continue
        for _step, command in _windows_unit_runs(job):
            assert _owner_tail(command) is not None, (
                f"{label} job {job_id!r} runs Windows units without scripts/ci_selections.py: "
                f"{shlex.join(command)}"
            )


def _assert_owner_shard_step(job: WorkflowNode, label: str, shard_count: int) -> WorkflowNode:
    runs = _windows_unit_runs(job)
    assert len(runs) == 1, f"{label} must run the Windows unit suite exactly once"
    step, command = runs[0]
    assert _owner_tail(command) == [
        "--shard-count",
        str(shard_count),
        "--shard-index",
        "$env:SHARD",
    ], f"{label} must run its Windows unit shard through scripts/ci_selections.py"
    assert "if" not in step and "continue-on-error" not in step, label
    return step


def _assert_pr_windows_units(ci: WorkflowNode, release: WorkflowNode) -> None:
    from scripts.ci_selections import SELECTIONS

    owner = SELECTIONS["windows-unit"]
    assert _pytest_roots(["pytest", *owner]) == list(WINDOWS_UNIT_ROOTS)
    assert "-m" not in owner and "-k" not in owner, "Windows units must not be filtered"
    assert ("-n", "4") in set(pairwise(owner))

    for workflow, label in ((ci, "ci.yml"), (release, "build-release.yml")):
        _assert_windows_units_route_through_owner(workflow, label)

    push_jobs = sorted(job_id for job_id in release["jobs"] if job_id.startswith("windows-unit-"))
    assert push_jobs, "main push must keep its Windows unit shards"
    for job_id in push_jobs:
        _assert_owner_shard_step(release["jobs"][job_id], job_id, len(push_jobs))
    full_step = workflow_step(workflow_job(release, "build-windows"), WINDOWS_FULL_UNIT_STEP)
    assert [_owner_tail(command) for command in _test_commands(full_step)] == [[]]

    count = len(WINDOWS_GATE_SHARD_JOBS)
    for index, job_id in enumerate(WINDOWS_GATE_SHARD_JOBS, 1):
        job = workflow_job(ci, job_id)
        assert job["env"] == {"SHARD": str(index)}
        unit_step = _assert_owner_shard_step(job, job_id, count)
        assert unit_step.get("name") == WINDOWS_UNIT_STEP
        compat = workflow_step(job, WINDOWS_COMPAT_STEP)
        # Integration contracts still run when a unit fails, for full signal.
        assert compat.get("if") == "${{ !cancelled() }}"
        assert "continue-on-error" not in compat
        [command] = [c for c in _test_commands(compat) if _pytest_roots(c)]
        assert ("-m", "windows_compat") in set(pairwise(command))
        assert _pytest_roots(command) == [f"@{SHARD_FILE_LIST}"]
        select = shard_file_list_args(workflow_step(job, SHARD_SELECT_STEP))
        pairs = set(pairwise(select))
        assert ("-m", "windows_compat") in pairs
        assert ("--shard-count", str(count)) in pairs
        assert ("--shard-index", "$env:SHARD") in pairs
        assert _shard_list_roots(select) == ["tests/integration"]


@pytest.fixture
def provisional_release() -> WorkflowNode:
    return deepcopy(load_workflow(RELEASE_WORKFLOW))


def test_pr_windows_gate_runs_every_windows_unit_node() -> None:
    _assert_pr_windows_units(
        load_workflow(REPO_ROOT / ".github/workflows/ci.yml"),
        load_workflow(RELEASE_WORKFLOW),
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "marker-only-units",
        "drop-unit-step",
        "unit-shard-count",
        "skip-unit-step",
        "tolerate-unit-failure",
        "skip-compat-step",
        "unit-root-in-compat",
        "compat-root-dropped",
        "push-bypasses-owner",
        "full-run-bypasses-owner",
        "owner-marker-filter",
    ],
)
def test_pr_windows_unit_drift_fails(
    provisional_ci: WorkflowNode,
    provisional_release: WorkflowNode,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    shard = workflow_job(provisional_ci, WINDOWS_GATE_SHARD_JOBS[-1])
    steps = shard["steps"]
    compat = workflow_step(shard, SHARD_SELECT_STEP)
    if mutation == "marker-only-units":
        # The pre-#4115 selection: windows_compat units only.
        steps.remove(workflow_step(shard, WINDOWS_UNIT_STEP))
        compat["run"] = compat["run"].replace("tests/integration", "tests/unit tests/integration")
    elif mutation == "drop-unit-step":
        steps.remove(workflow_step(shard, WINDOWS_UNIT_STEP))
    elif mutation == "unit-shard-count":
        unit = workflow_step(shard, WINDOWS_UNIT_STEP)
        unit["run"] = unit["run"].replace("--shard-count 4", "--shard-count 2")
    elif mutation == "skip-unit-step":
        workflow_step(shard, WINDOWS_UNIT_STEP)["if"] = "github.event_name != 'pull_request'"
    elif mutation == "tolerate-unit-failure":
        workflow_step(shard, WINDOWS_UNIT_STEP)["continue-on-error"] = True
    elif mutation == "skip-compat-step":
        workflow_step(shard, WINDOWS_COMPAT_STEP)["if"] = "success()"
    elif mutation == "unit-root-in-compat":
        compat["run"] = compat["run"].replace("tests/integration", "tests/integration tests/unit")
    elif mutation == "compat-root-dropped":
        compat["run"] = compat["run"].replace("tests/integration", "tests/integration/x.py")
    elif mutation == "push-bypasses-owner":
        step = workflow_step(
            workflow_job(provisional_release, "windows-unit-1"), WINDOWS_FULL_UNIT_STEP
        )
        step["run"] = step["run"].replace(
            " ".join(WINDOWS_UNIT_OWNER), "python -m pytest tests/unit tests/test_console.py"
        )
    elif mutation == "full-run-bypasses-owner":
        step = workflow_step(
            workflow_job(provisional_release, "build-windows"), WINDOWS_FULL_UNIT_STEP
        )
        step["run"] = "uv run pytest tests/unit tests/test_console.py -n auto"
    else:
        from scripts import ci_selections

        monkeypatch.setitem(
            ci_selections.SELECTIONS,
            "windows-unit",
            (*ci_selections.SELECTIONS["windows-unit"], "-m", "windows_compat"),
        )
    with pytest.raises(AssertionError):
        _assert_pr_windows_units(provisional_ci, provisional_release)


def _assert_lifecycle_smoke_marker_registered(markers: list[str]) -> None:
    """The `lifecycle_smoke` marker must be registered in pyproject.toml's
    canonical markers list. The CI invocation's `--strict-markers` flag
    turns an unregistered marker into a hard collection error, so this is
    a load-bearing prerequisite for the job to run at all -- not cosmetic
    documentation."""
    assert any(marker.startswith(f"{LIFECYCLE_SMOKE_MARKER}:") for marker in markers), (
        f"{LIFECYCLE_SMOKE_MARKER} marker must be registered in "
        "pyproject.toml's [tool.pytest.ini_options].markers so "
        "--strict-markers does not reject it"
    )
    assert any(marker.startswith(f"{LIFECYCLE_SMOKE_MERGE_GROUP_MARKER}:") for marker in markers), (
        f"{LIFECYCLE_SMOKE_MERGE_GROUP_MARKER} marker must be registered"
    )


def _assert_lifecycle_smoke_command(job: WorkflowNode) -> None:
    """The run step must select the complete lifecycle marker family."""
    step = workflow_step(job, LIFECYCLE_SMOKE_RUN_STEP)
    assert "if" not in step, "lifecycle-smoke test execution must be unconditional"
    assert "continue-on-error" not in step, "lifecycle-smoke test failures must fail the shard"
    pytest_commands = [tokens for tokens in shell_commands(step) if "pytest" in tokens]
    assert len(pytest_commands) == 1, (
        "lifecycle-smoke run step must contain exactly one pytest invocation"
    )
    command = pytest_commands[0]
    pytest_index = command.index("pytest")
    assert command[:pytest_index] == [
        "uv",
        "run",
        "--no-editable",
        "--extra",
        "dev",
        "python",
        "-m",
    ], (
        "lifecycle-smoke must use python -m pytest to load its repository plugin, "
        "on the non-editable installed build its count budgets are measured on (#6295)"
    )
    tokens = command[pytest_index + 1 :]
    assert "--strict-markers" in tokens, (
        "lifecycle-smoke must pass --strict-markers so an unregistered "
        "or typo'd marker name fails loudly instead of silently "
        "selecting zero tests"
    )
    worker_flags = [token for token in tokens if token.startswith(("-n", "--numprocesses"))]
    assert worker_flags == ["-n"], "lifecycle-smoke must use four bounded xdist workers"
    assert not any(token.startswith("--shard") for token in tokens), (
        "lifecycle-smoke must run its shard file list, not re-shard the collection"
    )
    assert "scripts.ci_sharding" not in tokens
    worker_index = tokens.index("-n")
    assert tokens[worker_index : worker_index + 2] == ["-n", "4"], (
        "lifecycle-smoke must use four bounded xdist workers"
    )
    assert [token for token in tokens if token.startswith("--dist")] == ["--dist"], (
        "lifecycle-smoke must use loadgroup to preserve xdist_group serialization"
    )
    scheduler_index = tokens.index("--dist")
    assert tokens[scheduler_index : scheduler_index + 2] == ["--dist", "loadgroup"], (
        "lifecycle-smoke must use loadgroup to preserve xdist_group serialization"
    )
    emitter = shard_file_list_args(workflow_step(job, SHARD_SELECT_STEP))
    pairs = [emitter[index : index + 2] for index in range(len(emitter) - 1)]
    for flag, value in (
        ("--shard-count", str(len(LIFECYCLE_SMOKE_SHARD_JOBS))),
        ("--shard-index", "$LIFECYCLE_SHARD"),
        ("--shard-durations", LIFECYCLE_SMOKE_DURATIONS),
        ("-m", LIFECYCLE_SMOKE_REQUIRED_EXPRESSION),
        ("--out", SHARD_FILE_LIST),
    ):
        assert emitter.count(flag) == 1 and [flag, value] in pairs, (
            f"lifecycle-smoke must select one shard's files with {flag} {value}"
        )
    assert _shard_list_roots(emitter) == list(LIFECYCLE_SMOKE_ROOTS), (
        f"lifecycle-smoke must bound marker collection to {LIFECYCLE_SMOKE_ROOTS!r}"
    )
    assert not any(token.startswith(("--splits", "--group")) for token in tokens)
    assert not any(
        token.startswith(("--deselect", "--ignore", "--maxfail")) or token == "-k"
        for token in tokens
    ), "lifecycle-smoke must not narrow the required selection"
    assert "-m" in tokens
    marker_index = tokens.index("-m")
    assert tokens[marker_index + 1] == LIFECYCLE_SMOKE_REQUIRED_EXPRESSION
    targets = [token for token in tokens if token.startswith(("tests", "@"))]
    assert targets == [f"@{SHARD_FILE_LIST}"], (
        "lifecycle-smoke must run only its shard's explicit test file list"
    )


def _replace_in_lifecycle_commands(job: WorkflowNode, before: str, after: str) -> None:
    """Apply one edit to the shard's file-list step and its pytest step."""
    for name in (SHARD_SELECT_STEP, LIFECYCLE_SMOKE_RUN_STEP):
        step = workflow_step(job, name)
        step["run"] = step["run"].replace(before, after)


def _assert_lifecycle_smoke_hermetic(job: WorkflowNode) -> None:
    assert "secrets" not in job

    # Job-level `env:` is inherited by every step in GitHub Actions, so a
    # credential bound there would bypass a step-only check (panel review
    # of #2247: python-architect, supply-chain-security-expert, and
    # test-coverage-expert independently found and proved this gap).
    job_env = job.get("env")
    if isinstance(job_env, dict):
        for key in (*FORBIDDEN_CREDENTIAL_ENV, *FORBIDDEN_NETWORK_ENV):
            assert key not in job_env, f"lifecycle-smoke job-level env must not bind {key}"

    for step in _run_steps(job):
        env = step.get("env")
        if isinstance(env, dict):
            for key in (*FORBIDDEN_CREDENTIAL_ENV, *FORBIDDEN_NETWORK_ENV):
                assert key not in env, f"lifecycle-smoke step must not bind {key}"
        run = step.get("run")
        if isinstance(run, str):
            for key in (*FORBIDDEN_CREDENTIAL_ENV, *FORBIDDEN_NETWORK_ENV):
                assert key not in run, f"lifecycle-smoke step must not reference {key}"
        # `with:` values can smuggle a credential expression (e.g. a
        # checkout `token:` input) past the env/run-only checks above.
        with_block = step.get("with")
        if isinstance(with_block, dict):
            for value in with_block.values():
                if not isinstance(value, str):
                    continue
                for key in FORBIDDEN_CREDENTIAL_EXPRESSIONS:
                    assert key not in value, (
                        f"lifecycle-smoke step `with:` must not reference {key}"
                    )


def _assert_lifecycle_smoke_e2e_mode(job: WorkflowNode) -> None:
    """Pin the non-network E2E opt-in and the count-budget requirement to the pytest step."""
    job_env = job.get("env")
    assert not isinstance(job_env, dict) or LIFECYCLE_SMOKE_E2E_ENV not in job_env, (
        f"{LIFECYCLE_SMOKE_E2E_ENV} must not be job-level"
    )

    run_step = workflow_step(job, LIFECYCLE_SMOKE_RUN_STEP)
    assert run_step.get("env") == {
        LIFECYCLE_SMOKE_E2E_ENV: LIFECYCLE_SMOKE_E2E_VALUE,
        LIFECYCLE_SMOKE_BUDGETS_ENV: "1",
    }, (
        f"{LIFECYCLE_SMOKE_RUN_STEP!r} must bind exactly "
        f"{LIFECYCLE_SMOKE_E2E_ENV}={LIFECYCLE_SMOKE_E2E_VALUE!r} and "
        f"{LIFECYCLE_SMOKE_BUDGETS_ENV}='1'"
    )
    for step in _run_steps(job):
        if step is run_step:
            continue
        env = step.get("env")
        assert not isinstance(env, dict) or LIFECYCLE_SMOKE_E2E_ENV not in env, (
            f"{LIFECYCLE_SMOKE_E2E_ENV} must appear only on {LIFECYCLE_SMOKE_RUN_STEP!r}"
        )


def _assert_lifecycle_smoke_required(merge_gate: WorkflowNode) -> None:
    gate = workflow_job(merge_gate, "gate")
    wait_step = workflow_step(gate, "Wait for all required checks")
    expected_checks = wait_step["env"]["EXPECTED_CHECKS"]
    assert isinstance(expected_checks, str)
    assert LIFECYCLE_SMOKE_CHECK in expected_checks


def _assert_marker_collection_non_empty(marker: str) -> None:
    """Runs a real `--collect-only` subprocess for the given marker
    expression and asserts pytest's exit code is 0, not 5 ("no tests
    collected"). Parameterized so the mutation test below can prove a
    marker guaranteed to match zero tests is caught by the exact same
    code path the real check exercises."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--collect-only",
            "--strict-markers",
            "-m",
            marker,
            *LIFECYCLE_SMOKE_ROOTS,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, (
        f"marker {marker!r} family must not be empty -- pytest exit "
        f"code {result.returncode} (5 == no tests collected):\n{result.stdout}\n{result.stderr}"
    )
    assert "collected" in result.stdout, f"expected a collection summary, got: {result.stdout}"


@functools.cache
def _collect_lifecycle_nodes(expression: str, shard: int | None = None) -> tuple[str, ...]:
    """Collect one lifecycle marker expression under the required environment.

    The collection reads only the checkout, so one session runs each selection once.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--collect-only",
            "--strict-markers",
            "-m",
            expression,
            *(
                list(LIFECYCLE_SMOKE_ROOTS)
                if shard is None
                else ci_sharding.shard_test_files(
                    list(LIFECYCLE_SMOKE_ROOTS),
                    expression,
                    len(LIFECYCLE_SMOKE_SHARD_JOBS),
                    ci_sharding.load_durations(REPO_ROOT / LIFECYCLE_SMOKE_DURATIONS),
                    REPO_ROOT,
                ).shards[shard - 1]
            ),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            **{key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            LIFECYCLE_SMOKE_E2E_ENV: LIFECYCLE_SMOKE_E2E_VALUE,
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return tuple(line for line in result.stdout.splitlines() if line.startswith("tests/"))


def _validated_lifecycle_node_set(nodes: Sequence[str], label: str) -> set[str]:
    """Return a non-empty node set, rejecting duplicate collection output."""
    assert nodes, f"{label} lifecycle selection must not be empty"
    node_set = set(nodes)
    assert len(node_set) == len(nodes), f"{label} lifecycle selection contains duplicate node IDs"
    return node_set


def _assert_lifecycle_partition_sets(
    full_nodes: Sequence[str],
    merge_group_nodes: Sequence[str],
    required_nodes: Sequence[str],
) -> None:
    """Validate independently collected lifecycle marker set relationships."""
    full = _validated_lifecycle_node_set(full_nodes, "full")
    merge_group = _validated_lifecycle_node_set(merge_group_nodes, "merge-group")
    required = _validated_lifecycle_node_set(required_nodes, "required")
    assert merge_group < full, (
        "merge-group lifecycle selection must be a strict subset of full; "
        f"{sorted(merge_group - full)[:5]} carry {LIFECYCLE_SMOKE_MERGE_GROUP_MARKER} "
        f"but are not collected by -m {LIFECYCLE_SMOKE_FULL_EXPRESSION}. Fix: the auto-add in "
        f"{LIFECYCLE_MARKER_IMPLICATION_HOOK} was removed or bypassed; restore it."
    )
    assert required.isdisjoint(merge_group), (
        "required lifecycle selection must be disjoint from merge-group"
    )
    assert required == full - merge_group, (
        "required lifecycle selection must equal full minus merge-group"
    )
    assert full == required | merge_group, (
        "full lifecycle selection must equal required union merge-group"
    )


def _assert_lifecycle_marker_partition() -> None:
    """Validate three independently collected lifecycle marker selections."""
    _assert_lifecycle_partition_sets(
        _collect_lifecycle_nodes(LIFECYCLE_SMOKE_FULL_EXPRESSION),
        _collect_lifecycle_nodes(LIFECYCLE_SMOKE_MERGE_GROUP_MARKER),
        _collect_lifecycle_nodes(LIFECYCLE_SMOKE_REQUIRED_EXPRESSION),
    )


def _assert_merge_group_full_lifecycle_path() -> None:
    """Pin the merge-group workflow path that executes the full integration root."""
    workflow = load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW)
    job = workflow_job(workflow, MERGE_GROUP_INTEGRATION_JOB)
    step = workflow_step(job, MERGE_GROUP_INTEGRATION_STEP)
    assert step["env"][LIFECYCLE_SMOKE_E2E_ENV] == LIFECYCLE_SMOKE_E2E_VALUE
    assert "uv run ./scripts/test-integration.sh" in step["run"]
    script = MERGE_GROUP_INTEGRATION_SCRIPT.read_text(encoding="utf-8")
    # Without PYTEST_TARGETS the script runs the whole root; the merge group
    # passes each shard's file list (guarded by the shard file-list drift test).
    assert "target_args=(${PYTEST_TARGETS:-tests/integration/})" in script
    assert 'python -m pytest "${target_args[@]}" -v' in script


def _assert_lifecycle_smoke_timeout(job: WorkflowNode) -> None:
    """Preserve measured setup headroom and the bounded whole-job deadline."""
    timeout = job.get("timeout-minutes")
    assert isinstance(timeout, int)
    assert timeout == LIFECYCLE_SMOKE_TIMEOUT_MINUTES, (
        "lifecycle-smoke needs its measured 30-minute whole-job budget, "
        "without an inadequate deadline or an unbounded increase"
    )


def _assert_lifecycle_smoke_aggregate(ci: WorkflowNode) -> None:
    """Require every explicit shard result, including fail-closed absent results."""
    job = workflow_job(ci, LIFECYCLE_SMOKE_JOB)
    assert job["name"] == LIFECYCLE_SMOKE_CHECK
    assert job["needs"] == list(LIFECYCLE_SMOKE_AGGREGATE_NEEDS)
    assert job["if"] == "always()"
    assert job["permissions"] == {}
    assert "continue-on-error" not in job
    step = workflow_step(job, LIFECYCLE_SMOKE_AGGREGATE_STEP)
    assert len(job["steps"]) == 1
    assert "if" not in step
    assert "continue-on-error" not in step
    assert step["env"] == {
        **{
            f"SHARD_{index}_RESULT": "${{ needs." + job_id + ".result }}"
            for index, job_id in enumerate(LIFECYCLE_SMOKE_SHARD_JOBS, 1)
        },
        "GATE_COVERAGE_RESULT": "${{ needs." + LIFECYCLE_SMOKE_GATE_COVERAGE_JOB + ".result }}",
    }
    _assert_success_results(
        step,
        (
            *(f"SHARD_{shard}_RESULT" for shard in LIFECYCLE_SMOKE_SHARDS),
            "GATE_COVERAGE_RESULT",
        ),
    )


def _assert_lifecycle_shard_partition(
    required_nodes: Sequence[str],
    shard_nodes: Sequence[Sequence[str]],
) -> None:
    required = _validated_lifecycle_node_set(required_nodes, "required")
    shards = [
        _validated_lifecycle_node_set(nodes, f"shard {index}")
        for index, nodes in enumerate(shard_nodes, 1)
    ]
    assert len(shards) == len(LIFECYCLE_SMOKE_SHARD_JOBS), "every lifecycle shard must be checked"
    union: set[str] = set()
    for shard in shards:
        assert union.isdisjoint(shard), "lifecycle shards must not overlap"
        union |= shard
    assert union == required, "lifecycle shard union must retain the required selection"


def test_lifecycle_shards_collect_exact_required_union() -> None:
    expression = LIFECYCLE_SMOKE_REQUIRED_EXPRESSION
    _assert_lifecycle_shard_partition(
        _collect_lifecycle_nodes(expression),
        [_collect_lifecycle_nodes(expression, shard) for shard in LIFECYCLE_SMOKE_SHARDS],
    )


def _largest_serial_unit(
    shard: Sequence[str], sources: Mapping[str, str], durations: Mapping[str, float]
) -> float:
    """The longest work one worker must run alone: one test or one xdist group."""
    members = set(shard)
    largest = 0.0
    groups: dict[str, float] = defaultdict(float)
    for node, seconds in durations.items():
        module, test = ci_sharding._entry_of(node)
        if module not in members and f"{module}::{test}" not in members:
            continue
        if test is not None:
            largest = max(largest, seconds)
        for group in set(ci_sharding._GROUP_NAME.findall(sources.get(module, ""))):
            groups[group] += seconds
    return max([largest, *groups.values()])


def _assert_lifecycle_shard_budget(
    shards: Sequence[tuple[float, float]],
    timeout_minutes: int,
    calibration: tuple[float, float] = (LIFECYCLE_SMOKE_WORKERS, LIFECYCLE_SMOKE_OVERHEAD_SECONDS),
) -> None:
    """Every shard must expect to finish well inside its job timeout.

    A shard takes its longest serial unit, then the rest of its serial seconds
    over the measured effective parallelism, plus the measured job overhead.
    """
    parallelism, overhead = calibration
    budget = LIFECYCLE_SMOKE_CAP_FRACTION * timeout_minutes * 60
    expected = [
        ci_sharding.projected_wall(seconds, largest, parallelism) + overhead
        for seconds, largest in shards
    ]
    assert max(expected) <= budget, (
        f"the largest lifecycle smoke shard is expected to take {max(expected):.0f}s, over "
        f"{budget:.0f}s ({LIFECYCLE_SMOKE_CAP_FRACTION:.0%} of {timeout_minutes} minutes); "
        f"re-measure {LIFECYCLE_SMOKE_DURATIONS} or add a shard"
    )


def test_lifecycle_shards_fit_their_timeout() -> None:
    roots = list(LIFECYCLE_SMOKE_ROOTS)
    durations = ci_sharding.load_durations(REPO_ROOT / LIFECYCLE_SMOKE_DURATIONS)
    sources = ci_sharding.select_test_modules(roots, LIFECYCLE_SMOKE_REQUIRED_EXPRESSION, REPO_ROOT)
    plan = ci_sharding.shard_test_files(
        roots,
        LIFECYCLE_SMOKE_REQUIRED_EXPRESSION,
        len(LIFECYCLE_SMOKE_SHARD_JOBS),
        durations,
        REPO_ROOT,
    )
    unmeasured = [
        module
        for module in sources
        if not any(node.partition("::")[0] == module for node in durations)
    ]
    assert len(unmeasured) <= LIFECYCLE_SMOKE_MAX_UNMEASURED * len(sources), (
        f"{len(unmeasured)} of {len(sources)} lifecycle smoke modules have no measured "
        f"duration in {LIFECYCLE_SMOKE_DURATIONS}; re-seed it (and {LIFECYCLE_SMOKE_WALLS}) "
        f"from a real run: {sorted(unmeasured)[:5]}"
    )
    _assert_lifecycle_shard_budget(
        [
            (seconds, _largest_serial_unit(shard, sources, durations))
            for shard, seconds in zip(plan.shards, plan.seconds, strict=True)
        ],
        LIFECYCLE_SMOKE_TIMEOUT_MINUTES,
        ci_sharding.lifecycle_calibration(REPO_ROOT / LIFECYCLE_SMOKE_WALLS),
    )


def test_lifecycle_calibration_covers_every_measured_shard() -> None:
    """The calibration never projects a recorded real shard below its measured walls."""
    parallelism, overhead = ci_sharding.lifecycle_calibration(REPO_ROOT / LIFECYCLE_SMOKE_WALLS)
    runs = json.loads((REPO_ROOT / LIFECYCLE_SMOKE_WALLS).read_text(encoding="utf-8"))["runs"]
    for shard in (shard for run in runs for shard in run["shards"]):
        projected = ci_sharding.projected_wall(shard["serial"], shard["pole"], parallelism)
        assert projected >= shard["pytest"] - 1e-6, shard
        assert projected + overhead >= shard["job"] - 1e-6, shard


@pytest.mark.parametrize(
    ("shards", "timeout_minutes"),
    [
        ([(2400.0, 0.0)] * 5, 15),
        ([(1600.0, 0.0)] * 4 + [(4000.0, 0.0)], 20),
        ([(1900.0, 0.0)] * 4 + [(1900.0, 700.0)], 20),
    ],
)
def test_lifecycle_shard_budget_overrun_fails(
    shards: list[tuple[float, float]], timeout_minutes: int
) -> None:
    with pytest.raises(AssertionError):
        _assert_lifecycle_shard_budget(shards, timeout_minutes)


def test_largest_serial_unit_counts_tests_and_whole_xdist_groups() -> None:
    sources = {"a.py": "", "b.py": 'xdist_group("home")', "c.py": 'xdist_group("home")'}
    durations = {"a.py::test_x": 50.0, "b.py::test_y": 40.0, "c.py::test_z": 30.0, "d.py::t": 99.0}
    assert _largest_serial_unit(["a.py"], sources, durations) == 50.0
    assert _largest_serial_unit(["a.py", "b.py", "c.py"], sources, durations) == 70.0


# One node per lifecycle shard plus one extra in the last, so every drift case
# below has the real shard count and reaches the check it names.
_PARTITION_NODES = [f"n{shard}" for shard in LIFECYCLE_SMOKE_SHARDS]
_PARTITION_REQUIRED = [*_PARTITION_NODES, "extra"]


def _partition_case(**changes: list[str]) -> list[list[str]]:
    """The valid partition with the named shards (``s1``..``sN``) replaced."""
    shards = [[node] for node in _PARTITION_NODES]
    shards[-1].append("extra")
    for key, nodes in changes.items():
        shards[int(key[1:]) - 1] = nodes
    return shards


_LAST = f"s{len(_PARTITION_NODES)}"
_PARTITION_DRIFT = {
    "empty-shard": (_partition_case(s1=[]), "must not be empty"),
    "overlap": (_partition_case(s2=["n1", "n2"]), "must not overlap"),
    "duplicate-node": (_partition_case(s1=["n1", "n1"]), "duplicate node IDs"),
    "stray-node": (
        _partition_case(**{_LAST: [_PARTITION_NODES[-1], "extra", "stray"]}),
        "union must retain",
    ),
    "incomplete-union": (
        _partition_case(**{_LAST: [_PARTITION_NODES[-1]]}),
        "union must retain",
    ),
    "missing-shard": (
        [*_partition_case()[:-2], [_PARTITION_NODES[-2], _PARTITION_NODES[-1], "extra"]],
        "every lifecycle shard must be checked",
    ),
}


def test_lifecycle_shard_partition_accepts_the_valid_case() -> None:
    _assert_lifecycle_shard_partition(_PARTITION_REQUIRED, _partition_case())


@pytest.mark.parametrize("case", sorted(_PARTITION_DRIFT))
def test_lifecycle_shard_partition_drift_fails(case: str) -> None:
    """Each drift trips its own check, never an earlier one (shard count, empty)."""
    shards, message = _PARTITION_DRIFT[case]
    with pytest.raises(AssertionError, match=message):
        _assert_lifecycle_shard_partition(_PARTITION_REQUIRED, shards)


@pytest.mark.parametrize("case", ["overlap", "incomplete-union"])
def test_lifecycle_shard_partition_case_clears_every_other_check(case: str) -> None:
    """Negative control: only the named check can catch it, so removing it turns the case red.

    The overlap case keeps the shard count, has no empty shard or duplicate and
    covers the required set exactly; the incomplete union keeps the count and is
    disjoint.
    """
    shards, _message = _PARTITION_DRIFT[case]
    assert len(shards) == len(LIFECYCLE_SMOKE_SHARD_JOBS)
    assert all(shards) and all(len(set(nodes)) == len(nodes) for nodes in shards)
    union = set().union(*map(set, shards))
    if case == "overlap":
        assert union == set(_PARTITION_REQUIRED)
    else:
        assert sum(map(len, shards)) == len(union)


@pytest.mark.parametrize("missing_job", LIFECYCLE_SMOKE_AGGREGATE_NEEDS)
def test_lifecycle_aggregate_missing_dependency_fails(
    provisional_ci: WorkflowNode, missing_job: str
) -> None:
    job = workflow_job(provisional_ci, LIFECYCLE_SMOKE_JOB)
    job["needs"].remove(missing_job)
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_aggregate(provisional_ci)


def test_lifecycle_aggregate_without_always_fails(provisional_ci: WorkflowNode) -> None:
    job = workflow_job(provisional_ci, LIFECYCLE_SMOKE_JOB)
    job["if"] = "success()"
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_aggregate(provisional_ci)


def test_lifecycle_aggregate_ignored_result_fails(provisional_ci: WorkflowNode) -> None:
    job = workflow_job(provisional_ci, LIFECYCLE_SMOKE_JOB)
    step = workflow_step(job, LIFECYCLE_SMOKE_AGGREGATE_STEP)
    step["run"] = step["run"].replace("exit 1", ":")
    with pytest.raises(AssertionError, match="invalid results"):
        _assert_lifecycle_smoke_aggregate(provisional_ci)


@pytest.mark.parametrize("shard", LIFECYCLE_SMOKE_SHARDS)
def test_lifecycle_aggregate_cannot_ignore_any_shard(
    provisional_ci: WorkflowNode, shard: int
) -> None:
    job = workflow_job(provisional_ci, LIFECYCLE_SMOKE_JOB)
    step = workflow_step(job, LIFECYCLE_SMOKE_AGGREGATE_STEP)
    step["run"] = step["run"].replace(f'[ "$SHARD_{shard}_RESULT" != success ]', "false")
    with pytest.raises(AssertionError, match="invalid results"):
        _assert_lifecycle_smoke_aggregate(provisional_ci)


def _assert_lifecycle_smoke_shard(ci: WorkflowNode, shard: int) -> None:
    job = workflow_job(ci, LIFECYCLE_SMOKE_SHARD_JOBS[shard - 1])
    assert job["name"] == f"Lifecycle Smoke Shard {shard} (Linux)"
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["permissions"] == {"contents": "read"}
    assert job["env"] == {"LIFECYCLE_SHARD": str(shard)}
    assert "if" not in job
    assert "continue-on-error" not in job
    _assert_lifecycle_smoke_timeout(job)
    _assert_lifecycle_smoke_command(job)
    _assert_lifecycle_smoke_e2e_mode(job)
    _assert_lifecycle_smoke_hermetic(job)


@pytest.mark.parametrize("shard", LIFECYCLE_SMOKE_SHARDS)
@pytest.mark.parametrize("field", ["selector", "conditional", "ignore-failure"])
def test_lifecycle_shard_binding_drift_fails(
    provisional_ci: WorkflowNode, shard: int, field: str
) -> None:
    job = workflow_job(provisional_ci, LIFECYCLE_SMOKE_SHARD_JOBS[shard - 1])
    if field == "selector":
        job["env"]["LIFECYCLE_SHARD"] = str(shard % len(LIFECYCLE_SMOKE_SHARDS) + 1)
    elif field == "conditional":
        job["if"] = "false"
    else:
        job["continue-on-error"] = True
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_shard(provisional_ci, shard)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("python -m pytest", "pytest"),
        ('--shard-index "$LIFECYCLE_SHARD"', ""),
        (f"@{SHARD_FILE_LIST}", " ".join(LIFECYCLE_SMOKE_ROOTS)),
        ("--durations=20", "--durations=20 -p scripts.ci_sharding --shard-count 11"),
        ('--shard-index "$LIFECYCLE_SHARD"', "--shard-index 1"),
        ("--shard-count 11", "--shard-count 10"),
        (f"--shard-durations {LIFECYCLE_SMOKE_DURATIONS}", ""),
        ("--durations=20", "--durations=20 --splits 2 --group 1"),
        ("--durations=20", "--durations=20 -k partial"),
    ],
)
def test_lifecycle_shard_command_drift_fails(
    provisional_lifecycle_job: WorkflowNode, before: str, after: str
) -> None:
    _replace_in_lifecycle_commands(provisional_lifecycle_job, before, after)
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


@pytest.mark.parametrize("field", ["if", "continue-on-error"])
def test_lifecycle_shard_step_cannot_suppress_execution_or_failure(
    provisional_lifecycle_job: WorkflowNode, field: str
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step[field] = True
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_is_required_and_hermetic() -> None:
    """Pins the new PR-time gate as a semantic contract, not an exact
    target list: the marker is registered, the command selects
    declaratively via that marker within a bounded root, the job stays
    hermetic and required, and the marker family actually collects tests
    right now. This is the positive half of the guard -- the mutation
    tests below prove it actually catches drift rather than trivially
    passing."""
    ci = load_workflow(REPO_ROOT / ".github" / "workflows" / "ci.yml")
    for shard in LIFECYCLE_SMOKE_SHARDS:
        _assert_lifecycle_smoke_shard(ci, shard)

    _assert_lifecycle_smoke_marker_registered(_pytest_ini_markers())
    _assert_lifecycle_marker_partition()
    _assert_merge_group_full_lifecycle_path()
    _assert_lifecycle_smoke_aggregate(ci)

    merge_gate = load_workflow(REPO_ROOT / ".github" / "workflows" / "merge-gate.yml")
    _assert_lifecycle_smoke_required(merge_gate)


@pytest.fixture(params=LIFECYCLE_SMOKE_SHARD_JOBS)
def provisional_lifecycle_job(
    provisional_ci: WorkflowNode, request: pytest.FixtureRequest
) -> WorkflowNode:
    return workflow_job(provisional_ci, request.param)


@pytest.mark.parametrize("timeout", [None, 0, 8, 15, 20, 45])
def test_lifecycle_smoke_timeout_drift_fails(
    provisional_lifecycle_job: WorkflowNode, timeout: int | None
) -> None:
    """Reject missing, inadequate, and inflated whole-job budgets."""
    provisional_lifecycle_job["timeout-minutes"] = timeout
    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_timeout(provisional_lifecycle_job)


def test_lifecycle_smoke_exclusion_dropped_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    _replace_in_lifecycle_commands(
        provisional_lifecycle_job,
        LIFECYCLE_SMOKE_REQUIRED_EXPRESSION,
        LIFECYCLE_SMOKE_FULL_EXPRESSION,
    )

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_marker_expression_substitution_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    _replace_in_lifecycle_commands(
        provisional_lifecycle_job,
        LIFECYCLE_SMOKE_REQUIRED_EXPRESSION,
        "lifecycle_smoke or lifecycle_merge_group",
    )

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_unbounded_root_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    _replace_in_lifecycle_commands(
        provisional_lifecycle_job, " ".join(LIFECYCLE_SMOKE_ROOTS), "tests"
    )

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_strict_markers_flag_dropped_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    """Proves the guard fails if --strict-markers is silently dropped
    from the invocation -- without it, a future typo in the marker name
    would silently collect zero tests (or the wrong tests) instead of
    erroring loudly at collection time."""
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["run"] = step["run"].replace("--strict-markers ", "")

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_e2e_flag_dropped_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step.pop("env")

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_e2e_mode(provisional_lifecycle_job)


@pytest.mark.parametrize(
    "parallel_args",
    [
        "",
        "-n 0 --dist loadgroup",
        "-n auto --dist loadgroup",
        "-n 2 --dist loadgroup",
        "-n 3 --dist loadgroup",
        "-n 4 --dist worksteal",
        "-n 4 --dist loadgroup --numprocesses=auto",
        "-n 4 --dist loadgroup --dist=load",
    ],
)
def test_lifecycle_smoke_parallelism_drift_fails(
    provisional_lifecycle_job: WorkflowNode, parallel_args: str
) -> None:
    """Keep the runtime budget without dropping grouping or allowing unbounded workers."""
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["run"] = step["run"].replace("-n 4 --dist loadgroup", parallel_args)

    with pytest.raises(AssertionError, match=r"workers|loadgroup"):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_e2e_flag_wrong_value_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["env"][LIFECYCLE_SMOKE_E2E_ENV] = "true"

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_e2e_mode(provisional_lifecycle_job)


def test_lifecycle_smoke_e2e_flag_at_job_level_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step.pop("env")
    provisional_lifecycle_job["env"] = {
        LIFECYCLE_SMOKE_E2E_ENV: LIFECYCLE_SMOKE_E2E_VALUE,
    }

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_e2e_mode(provisional_lifecycle_job)


def test_lifecycle_smoke_marker_not_registered_fails() -> None:
    """Proves the guard fails if the lifecycle_smoke marker is silently
    dropped from pyproject.toml's registered markers list -- the state
    that would make --strict-markers reject every
    @pytest.mark.lifecycle_smoke decorator at collection time."""
    markers = [m for m in _pytest_ini_markers() if not m.startswith(f"{LIFECYCLE_SMOKE_MARKER}:")]

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_marker_registered(markers)


def test_lifecycle_smoke_marker_family_empty_fails() -> None:
    """Proves the collection-non-empty check would fail loudly (pytest
    exit code 5, "no tests collected") if the lifecycle_smoke family ever
    became empty -- e.g. if every @pytest.mark.lifecycle_smoke were
    stripped from the four modules and the AC14 function. Exercises the
    exact same subprocess code path as
    _assert_lifecycle_smoke_collection_non_empty, with a marker name
    guaranteed to match zero tests today."""
    with pytest.raises(AssertionError):
        _assert_marker_collection_non_empty("lifecycle_smoke_nonexistent_probe_marker")


@pytest.mark.parametrize("empty_index", (0, 1, 2))
def test_lifecycle_marker_partition_rejects_empty_selection(empty_index: int) -> None:
    selections = [["a", "b"], ["b"], ["a"]]
    selections[empty_index] = []

    with pytest.raises(AssertionError, match="must not be empty"):
        _assert_lifecycle_partition_sets(*selections)


def test_lifecycle_marker_partition_rejects_merge_group_outside_full() -> None:
    with pytest.raises(AssertionError, match="strict subset"):
        _assert_lifecycle_partition_sets(["a", "b"], ["outside"], ["a", "b"])


def test_lifecycle_marker_partition_rejects_required_merge_overlap() -> None:
    with pytest.raises(AssertionError, match="must be disjoint"):
        _assert_lifecycle_partition_sets(["a", "b"], ["b"], ["a", "b"])


@pytest.mark.parametrize("required", (["a"], ["a", "outside"]))
def test_lifecycle_marker_partition_rejects_missing_or_extra_required(
    required: list[str],
) -> None:
    with pytest.raises(AssertionError, match="full minus merge-group"):
        _assert_lifecycle_partition_sets(["a", "b", "c"], ["c"], required)


@pytest.mark.parametrize("duplicate_index", (0, 1, 2))
def test_lifecycle_marker_partition_rejects_duplicate_node_ids(
    duplicate_index: int,
) -> None:
    selections = [["a", "b"], ["b"], ["a"]]
    selections[duplicate_index].append(selections[duplicate_index][0])

    with pytest.raises(AssertionError, match="duplicate node IDs"):
        _assert_lifecycle_partition_sets(*selections)


def test_lifecycle_smoke_duplicate_pytest_invocation_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["run"] = f"{step['run']}\n{step['run']}"

    with pytest.raises(AssertionError, match="exactly one pytest invocation"):
        _assert_lifecycle_smoke_command(provisional_lifecycle_job)


def test_lifecycle_smoke_credential_env_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    """Proves the guard fails if this job is ever wired to a credential,
    which would break the hermetic/no-credentials contract the PR-time
    critical path depends on."""
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["env"] = {"GITHUB_APM_PAT": "${{ secrets.GITHUB_APM_PAT }}"}

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_hermetic(provisional_lifecycle_job)


def test_lifecycle_smoke_network_integration_env_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["env"]["APM_RUN_INTEGRATION_TESTS"] = "1"

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_hermetic(provisional_lifecycle_job)


def test_lifecycle_smoke_job_level_credential_env_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    """Proves the guard fails if a credential is bound at job-level `env:`
    rather than step-level -- job-level env is inherited by every step in
    GitHub Actions, so this is a distinct injection vector from the
    step-level case above, not a duplicate of it. Panel review of #2247
    found this gap independently in three lenses (architecture, supply
    chain security, test coverage) and it was empirically confirmed:
    without this fix, the same mutation on `job["env"]` passed silently."""
    provisional_lifecycle_job["env"] = {"GITHUB_APM_PAT": "${{ secrets.GITHUB_APM_PAT }}"}

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_hermetic(provisional_lifecycle_job)


def test_lifecycle_smoke_with_block_credential_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    """Proves the guard fails if a credential expression is smuggled
    through a step's `with:` block (e.g. an actions/checkout `token:`
    input) instead of `env:`/`run:` -- a third distinct injection vector
    flagged by the supply-chain-security-expert panelist."""
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["with"] = {"token": "${{ secrets.GITHUB_APM_PAT }}"}

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_hermetic(provisional_lifecycle_job)


def test_lifecycle_smoke_github_token_expression_alias_fails(
    provisional_lifecycle_job: WorkflowNode,
) -> None:
    """Proves the guard catches the `${{ github.token }}` context alias,
    which resolves to the same automatic GITHUB_TOKEN but does not
    contain the `GITHUB_TOKEN` substring FORBIDDEN_CREDENTIAL_ENV alone
    would catch."""
    step = workflow_step(provisional_lifecycle_job, LIFECYCLE_SMOKE_RUN_STEP)
    step["with"] = {"token": "${{ github.token }}"}

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_hermetic(provisional_lifecycle_job)


def test_lifecycle_smoke_removed_from_expected_checks_fails() -> None:
    """Proves the guard fails if Lifecycle Smoke is dropped from
    merge-gate's EXPECTED_CHECKS -- i.e. the job could exist and pass
    while silently no longer blocking merges."""
    merge_gate = deepcopy(load_workflow(REPO_ROOT / ".github" / "workflows" / "merge-gate.yml"))
    gate = workflow_job(merge_gate, "gate")
    wait_step = workflow_step(gate, "Wait for all required checks")
    wait_step["env"]["EXPECTED_CHECKS"] = wait_step["env"]["EXPECTED_CHECKS"].replace(
        LIFECYCLE_SMOKE_CHECK, "REMOVED"
    )

    with pytest.raises(AssertionError):
        _assert_lifecycle_smoke_required(merge_gate)


# Shard layout (#4030): PR unit parallelism, main-push Windows unit shards and
# the macOS arm64 unit/build split. Same selections; only the layout changes.
RELEASE_WORKFLOW = REPO_ROOT / ".github/workflows/build-release.yml"
UNIT_SHARD_STEP = "Run tests with coverage"
WINDOWS_UNIT_SHARD_JOBS = ("windows-unit-1", "windows-unit-2", "windows-unit-3")
WINDOWS_PUSH_BUILD_JOB = "build-windows-push"
WINDOWS_PUSH_GATE_STEP = "Require Windows push tests"
MACOS_ARM_UNIT_JOB = "unit-macos-arm"
MACOS_ARM_BUILD_JOB = "build-and-validate-macos-arm"
MACOS_UNIT_COMMAND = "uv run pytest tests/unit tests/test_console.py -n auto --dist worksteal"
PROMOTED_SKIP = "needs.release-plan.outputs.mode == 'promoted' && needs.{job}.result == 'skipped'"


@pytest.fixture
def release_workflow() -> WorkflowNode:
    return deepcopy(load_workflow(RELEASE_WORKFLOW))


def _assert_unit_shard_layout(ci: WorkflowNode) -> None:
    job = workflow_job(ci, "build-and-test-shard")
    assert job["strategy"]["matrix"]["shard"] == [1, 2]
    tokens = shlex.split(workflow_step(job, UNIT_SHARD_STEP)["run"].replace("\\\n", " "))
    pairs = list(pairwise(tokens))
    assert ("--shard-count", "2") in pairwise(
        shard_file_list_args(workflow_step(job, SHARD_SELECT_STEP))
    )
    worker_flags = [t for t in tokens if t.startswith(("-n", "--numprocesses", "--dist"))]
    assert worker_flags == ["-n", "--dist"], "PR unit shards must set xdist exactly once"
    assert ("-n", "auto") in pairs and ("--dist", "worksteal") in pairs


def _assert_windows_unit_layout(release: WorkflowNode) -> None:
    jobs = release["jobs"]
    shard_jobs = tuple(sorted(j for j in jobs if j.startswith("windows-unit-")))
    assert shard_jobs == WINDOWS_UNIT_SHARD_JOBS
    count = len(WINDOWS_UNIT_SHARD_JOBS)
    for index, job_id in enumerate(WINDOWS_UNIT_SHARD_JOBS, 1):
        job = jobs[job_id]
        assert job["name"] == f"Windows units ({index}/{count})"
        assert job["env"] == {"SHARD": str(index)}
        assert "continue-on-error" not in job
        step = workflow_step(job, "Run unit tests (Windows diagnostics)")
        assert f"--shard-count {count} --shard-index $env:SHARD" in step["run"]
    build = jobs[WINDOWS_PUSH_BUILD_JOB]
    assert build["needs"] == ["release-plan", "windows-installer", *WINDOWS_UNIT_SHARD_JOBS]
    expected = ["${{ needs.release-plan.outputs.mode }}"] + [
        "${{ needs." + dep + ".result }}" for dep in build["needs"]
    ]
    assert build["env"]["PUSH_RESULTS"].split(":") == expected
    gate = workflow_step(build, WINDOWS_PUSH_GATE_STEP)
    values = ["push"] + ["success"] * len(build["needs"])

    def accepts(parts: list[str]) -> bool:
        return run_bash(gate["run"], env={"PUSH_RESULTS": ":".join(parts)}).returncode == 0

    assert accepts(values), "Windows push gate must accept every shard succeeding"
    for index in range(1, len(values)):
        for result in ("failure", "cancelled", "skipped", ""):
            assert not accepts([*values[:index], result, *values[index + 1 :]]), (
                f"Windows push gate accepted {result!r} at position {index}"
            )
    assert not accepts(values[:-1]), "Windows push gate accepted a missing shard"


RELEASE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-release.yml"
RELEASE_PLAN_JOB = "release-plan"
# Jobs that never run on a tag push, so the tag reachability gate need not precede them.
RELEASE_PLAN_EXEMPT_CONDITIONS = {
    "github.event_name == 'push' && github.ref_type == 'branch'": (
        "windows-installer",
        "windows-unit-1",
        "windows-unit-2",
        "windows-unit-3",
    ),
    "github.event_name == 'repository_dispatch' && github.event.action == 'publish-existing-tag'": (
        "recover-tag",
    ),
}


def _needs_closure(jobs: WorkflowNode, job_id: str) -> set[str]:
    seen: set[str] = set()
    pending = [job_id]
    while pending:
        needs = jobs[pending.pop()].get("needs") or []
        for dep in [needs] if isinstance(needs, str) else needs:
            if dep not in seen:
                seen.add(dep)
                pending.append(dep)
    return seen


def _assert_release_plan_gates_tag_runs(release: WorkflowNode) -> None:
    """The release plan (tag reachability, then evidence) precedes every job a tag push runs."""
    jobs = release["jobs"]
    plan = workflow_job(release, RELEASE_PLAN_JOB)
    step = workflow_step(plan, "Decide validation mode")
    assert step["run"] == "python3 scripts/release_plan.py"
    names = [step.get("name") for step in plan["steps"]]
    bar_name = "Check the release bar and the approved notes digest"
    assert names.index(bar_name) < names.index("Decide validation mode")
    bar = workflow_step(plan, bar_name)
    assert "release-check" in bar["run"] and "continue-on-error" not in bar
    assert '--approved-sha256-from-tag "$REF_NAME"' in bar["run"]
    notes = workflow_step(plan, "Extract the release notes body")
    assert "if" not in notes and "cmp release-notes.md expected-notes.md" in notes["run"]
    publish = workflow_step(workflow_job(release, "create-release"), "Create GitHub Release")
    assert publish["with"]["generate_release_notes"] is False
    assert publish["with"]["body_path"] == "./dist/release-notes/release-notes.md"
    assert "if" not in step and "continue-on-error" not in step
    assert "continue-on-error" not in plan
    exempt: dict[str, tuple[str, ...]] = {}
    for job_id, job in jobs.items():
        if job_id == RELEASE_PLAN_JOB:
            continue
        if RELEASE_PLAN_JOB in _needs_closure(jobs, job_id):
            continue
        condition = " ".join(str(job.get("if", "")).split())
        exempt.setdefault(condition, ())
        exempt[condition] += (job_id,)
    assert exempt == RELEASE_PLAN_EXEMPT_CONDITIONS, exempt


def test_release_plan_precedes_every_tag_build_and_publish_job() -> None:
    _assert_release_plan_gates_tag_runs(load_workflow(RELEASE_WORKFLOW_PATH))


@pytest.mark.parametrize(
    ("job_id", "mutation"),
    [
        ("create-release", "drop-plan"),
        ("build-linux-x86", "drop-plan"),
        ("publish-pypi", "drop-plan"),
        ("windows-installer", "run-on-tags"),
        ("release-plan", "continue-on-error"),
    ],
)
def test_release_plan_gate_drift_fails(job_id: str, mutation: str) -> None:
    release = load_workflow(RELEASE_WORKFLOW_PATH)
    job = workflow_job(release, job_id)
    if mutation == "drop-plan":
        job["needs"] = []
    elif mutation == "run-on-tags":
        job["if"] = "github.event_name == 'push'"
    else:
        job["continue-on-error"] = True
    with pytest.raises(AssertionError):
        _assert_release_plan_gates_tag_runs(release)


def _assert_macos_arm_split(release: WorkflowNode) -> None:
    jobs = release["jobs"]
    unit = jobs[MACOS_ARM_UNIT_JOB]
    build = jobs[MACOS_ARM_BUILD_JOB]
    assert unit["runs-on"] == build["runs-on"] == "macos-latest"
    assert unit["needs"] == build["needs"] == ["release-plan"]
    assert unit["if"] == (
        "needs.release-plan.outputs.mode != 'push' && needs.release-plan.outputs.run_unit == 'true'"
    )
    assert "continue-on-error" not in unit
    unit_steps = _run_steps(unit)
    step = unit_steps[-1]
    assert step["run"] == MACOS_UNIT_COMMAND
    assert "if" not in step and "continue-on-error" not in step
    setup = [s for s in _run_steps(build) if s.get("name") != "Build binary"]
    assert unit_steps[:-1] == setup[: len(unit_steps) - 1], "unit job must keep the build setup"
    for job_id in (MACOS_ARM_BUILD_JOB, "build-and-validate-macos-intel"):
        assert all("tests/unit" not in str(s.get("run", "")) for s in _run_steps(jobs[job_id]))
    for consumer in ("create-release", "daily-release-smoke-signal"):
        assert MACOS_ARM_UNIT_JOB in jobs[consumer]["needs"], consumer
    condition = " ".join(jobs["create-release"]["if"].split())
    assert (
        f"(needs.{MACOS_ARM_UNIT_JOB}.result == 'success' || "
        f"({PROMOTED_SKIP.format(job=MACOS_ARM_UNIT_JOB)}))"
    ) in condition


def test_shard_layout_matches_issue_4030() -> None:
    _assert_unit_shard_layout(load_workflow(REPO_ROOT / ".github/workflows/ci.yml"))
    release = load_workflow(RELEASE_WORKFLOW)
    _assert_windows_unit_layout(release)
    _assert_macos_arm_split(release)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("-n auto --dist worksteal", "-n 2 --dist worksteal"),
        ("-n auto --dist worksteal", "-n auto --dist load"),
        ("-n auto --dist worksteal", "-n auto --dist worksteal -n 2"),
        ("--shard-count 2", "--shard-count 3"),
    ],
)
def test_unit_shard_layout_drift_fails(
    provisional_ci: WorkflowNode, before: str, after: str
) -> None:
    job = workflow_job(provisional_ci, "build-and-test-shard")
    for name in (SHARD_SELECT_STEP, UNIT_SHARD_STEP):
        step = workflow_step(job, name)
        step["run"] = step["run"].replace(before, after)
    with pytest.raises(AssertionError):
        _assert_unit_shard_layout(provisional_ci)


@pytest.mark.parametrize(
    "mutation", ["drop-shard", "drop-need", "drop-result", "count", "ignore-gate"]
)
def test_windows_unit_layout_drift_fails(release_workflow: WorkflowNode, mutation: str) -> None:
    jobs = release_workflow["jobs"]
    build = jobs[WINDOWS_PUSH_BUILD_JOB]
    if mutation == "drop-shard":
        del jobs["windows-unit-3"]
    elif mutation == "drop-need":
        build["needs"].remove("windows-unit-3")
    elif mutation == "drop-result":
        build["env"]["PUSH_RESULTS"] = build["env"]["PUSH_RESULTS"].rsplit(":", 1)[0]
    elif mutation == "count":
        step = workflow_step(jobs["windows-unit-1"], "Run unit tests (Windows diagnostics)")
        step["run"] = step["run"].replace("--shard-count 3", "--shard-count 2")
    else:
        gate = workflow_step(build, WINDOWS_PUSH_GATE_STEP)
        gate["run"] = gate["run"].replace("test ", "true ")
    with pytest.raises(AssertionError):
        _assert_windows_unit_layout(release_workflow)


@pytest.mark.parametrize(
    "mutation", ["drop-unit", "unit-selection", "release-need", "release-gate", "unit-in-build"]
)
def test_macos_arm_split_drift_fails(release_workflow: WorkflowNode, mutation: str) -> None:
    jobs = release_workflow["jobs"]
    if mutation == "drop-unit":
        del jobs[MACOS_ARM_UNIT_JOB]
    elif mutation == "unit-selection":
        jobs[MACOS_ARM_UNIT_JOB]["steps"][-1]["run"] += " -k smoke"
    elif mutation == "release-need":
        jobs["create-release"]["needs"].remove(MACOS_ARM_UNIT_JOB)
    elif mutation == "release-gate":
        jobs["create-release"]["if"] = jobs["create-release"]["if"].replace(
            f"needs.{MACOS_ARM_UNIT_JOB}.result == 'success'", "true"
        )
    else:
        jobs[MACOS_ARM_BUILD_JOB]["steps"].append({"run": MACOS_UNIT_COMMAND})
    with pytest.raises((AssertionError, KeyError)):
        _assert_macos_arm_split(release_workflow)


# Shard file lists (#4120, PERF-H8). Every sharded job runs an explicit,
# disjoint list of test files (or, for a module too heavy for one shard, its
# top-level test node IDs) written by `python -m scripts.ci_sharding files`,
# so a shard imports only its own modules. The drift guard collects every
# sharded root once on this SHA and requires each job's shards to cover
# every selected node exactly once.
SHARD_SEED_DIR = ".github/ci-durations/"
# Sharded jobs whose shard count is planned at run time: check the planner's cap.
PLANNED_SHARD_COUNTS = {
    "integration-linux-x86": 8,
    "integration-linux-arm": 6,
    "integration-tests-shard": 24,
}
SHARD_FILE_LIST_JOBS = (
    ("ci.yml", "windows-compat-gate-1"),
    ("ci.yml", "build-and-test-shard"),
    ("ci.yml", "lifecycle-smoke-shard-1"),
    ("build-release.yml", "integration-linux-x86"),
    ("build-release.yml", "integration-linux-arm"),
    ("build-release.yml", "integration-macos-arm"),
    ("ci-integration.yml", "integration-tests-shard"),
)
SHARDED_ROOTS = (
    "tests/unit",
    "tests/integration",
    "tests/lifecycle",
    "tests/test_console.py",
    "tests/red_team",
    "tests/fixtures/policy",
)


def shard_file_list_args(step: WorkflowNode) -> list[str]:
    """Arguments of the one `scripts.ci_sharding files` command in a step.

    A `${{ ... }}` expression stays one token (its inner spaces dropped).
    """
    run = re.sub(r"\$\{\{\s*(.*?)\s*\}\}", lambda match: "${{" + match.group(1) + "}}", step["run"])
    commands = [
        tokens for tokens in shell_commands({**step, "run": run}) if "scripts.ci_sharding" in tokens
    ]
    assert len(commands) == 1, f"{step.get('name')!r} must run the shard file-list emitter once"
    command = commands[0]
    index = command.index("scripts.ci_sharding")
    assert command[index + 1 : index + 2] == ["files"], "the emitter must run its files mode"
    return command[index + 2 :]


def _shard_list_roots(args: Sequence[str]) -> list[str]:
    return list(ci_sharding._files_parser().parse_args([*_resolved_index(args)]).targets)


def _resolved_index(args: Sequence[str]) -> list[str]:
    tokens = list(args)
    if "--shard-index" in tokens:
        tokens[tokens.index("--shard-index") + 1] = "1"
    return tokens


def _resolve_job_tokens(
    args: Sequence[str], job: WorkflowNode, job_id: str, workflow: WorkflowNode
) -> list[str]:
    """Bind the workflow expressions an emitter command uses to checkable values."""
    env = {key: str(value) for key, value in effective_env(workflow, job, {}).items()}
    resolved: list[str] = []
    for token in _resolved_index(args):
        for key in sorted(env, key=len, reverse=True):
            token = token.replace("${{env." + key + "}}", env[key]).replace("$" + key, env[key])
        if token.replace("${{ ", "${{").startswith("${{needs.integration-plan.outputs."):
            token = str(PLANNED_SHARD_COUNTS[job_id])
        # scripts/ci-shard-durations.sh seeds shard-plan/ from the committed seeds.
        if token == "shard-plan/merge-queue.json":
            token = "shard-plan/linux-x86_64.json"
        resolved.append(token.replace("shard-plan/", SHARD_SEED_DIR))
    return resolved


def _job_shards(
    workflow: str, job_id: str, shard_count: int | None = None
) -> tuple[argparse.Namespace, list[tuple[str, ...]]]:
    """Every shard's file list for one sharded job, through the canonical emitter."""
    args, plan, _durations = _job_plan(workflow, job_id, shard_count)
    return args, [tuple(shard) for shard in plan.shards]


def _job_plan(
    workflow: str, job_id: str, shard_count: int | None = None
) -> tuple[argparse.Namespace, ci_sharding.FilePartition, dict[str, float]]:
    """One sharded job's plan and the durations it balanced, as the emitter computes them."""
    workflow_data = load_workflow(REPO_ROOT / ".github/workflows" / workflow)
    job = workflow_job(workflow_data, job_id)
    raw = shard_file_list_args(workflow_step(job, SHARD_SELECT_STEP))
    args = ci_sharding._files_parser().parse_args(
        _resolve_job_tokens(raw, job, job_id, workflow_data)
    )
    if shard_count is not None:
        args.shard_count = shard_count
    durations = ci_sharding.load_durations(REPO_ROOT / args.shard_durations)
    if job_id == "integration-tests-shard":
        durations = ci_sharding.merge_time_durations(
            durations, ci_sharding.load_durations(REPO_ROOT / INTEGRATION_MEASURED_DURATIONS)
        )
    plan = ci_sharding.shard_test_files(
        args.targets,
        args.marker_expression,
        args.shard_count,
        durations,
        REPO_ROOT,
    )
    return args, plan, durations


def _windows_unit_shards() -> list[tuple[str, ...]]:
    from scripts import ci_selections

    shards: list[tuple[str, ...]] = []
    for index in range(1, len(WINDOWS_GATE_SHARD_JOBS) + 1):
        args = ci_selections.shard_pytest_args(
            "windows-unit",
            ["--shard-count", str(len(WINDOWS_GATE_SHARD_JOBS)), "--shard-index", str(index)],
        )
        shards.append(tuple(arg for arg in args if arg.startswith("tests/")))
    return shards


def _selected_nodes(
    inventory: dict[str, list[str]], roots: Sequence[str], expression: str | None
) -> set[str]:
    from _pytest.mark.expression import Expression

    compiled = Expression.compile(expression) if expression else None
    selected: set[str] = set()
    for node, markers in inventory.items():
        path = node.split("::", 1)[0]
        if not any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots):
            continue
        if compiled is None or compiled.evaluate(_marker_matcher(set(markers))):
            selected.add(node)
    return selected


def _marker_matcher(names: set[str]):
    return lambda name, /, **_kwargs: name in names


def _assert_shard_entries_partition(
    selected: set[str],
    collected: set[str],
    shards: Sequence[Sequence[str]],
    label: str,
    groups: Mapping[str, str] | None = None,
) -> None:
    """Every selected node runs on exactly one shard; every node ID entry exists."""
    owners: dict[str, list[int]] = {}
    for index, shard in enumerate(shards, 1):
        assert shard, f"{label}: shard {index} has no test files"
        for entry in shard:
            assert entry not in owners, f"{label}: {entry} is listed on two shards"
            owners[entry] = [index]
            if "::" in entry:
                assert any(
                    node == entry or node.startswith((entry + "::", entry + "["))
                    for node in collected
                ), f"{label}: shard {index} names {entry}, which pytest does not collect"
    dropped: list[str] = []
    duplicated: list[str] = []
    group_owners: dict[str, set[int]] = defaultdict(set)
    for node in sorted(selected):
        module, _, rest = node.partition("::")
        top = re.split(r"::|\[", rest, maxsplit=1)[0]
        hits = [owner for key in (module, f"{module}::{top}") for owner in owners.get(key, [])]
        if not hits:
            dropped.append(node)
        elif len(hits) > 1:
            duplicated.append(node)
        elif groups and node in groups:
            group_owners[groups[node]].update(hits)
    assert not dropped, (
        f"{label}: shard file lists drop {len(dropped)} selected tests a full collect "
        f"finds, e.g. {dropped[:3]}; add their modules to the selection"
    )
    assert not duplicated, f"{label}: tests run on two shards, e.g. {duplicated[:3]}"
    split_groups = {
        group: sorted(owners) for group, owners in group_owners.items() if len(owners) > 1
    }
    assert not split_groups, f"{label}: xdist groups span shards: {split_groups}"


# A full collect of the suite. Every test that uses it is in xdist group
# "ci_topology_full_collection", so one worker builds it instead of each worker (#5899).
@pytest.fixture(scope="module")
def full_collection(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """One full collect of every sharded root on this SHA, with each node's markers."""
    out = tmp_path_factory.mktemp("shard-inventory") / "inventory.json"
    groups = out.with_name("groups.json")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--collect-only",
            "-p",
            "scripts.ci_sharding",
            "--shard-inventory-out",
            str(out),
            "--shard-group-inventory-out",
            str(groups),
            # Override addopts' -m so every job's own expression is evaluated here.
            "-m",
            "",
            *SHARDED_ROOTS,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env={
            **{key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            LIFECYCLE_SMOKE_E2E_ENV: LIFECYCLE_SMOKE_E2E_VALUE,
        },
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    return (
        json.loads(out.read_text(encoding="utf-8")),
        json.loads(groups.read_text(encoding="utf-8")),
    )


@pytest.mark.xdist_group(name="ci_topology_full_collection")
@pytest.mark.parametrize(("workflow", "job_id"), SHARD_FILE_LIST_JOBS)
def test_shard_file_lists_match_full_collection(
    full_collection: tuple[dict[str, list[str]], dict[str, str]], workflow: str, job_id: str
) -> None:
    inventory, groups = full_collection
    args, shards = _job_shards(workflow, job_id)
    _assert_shard_entries_partition(
        _selected_nodes(inventory, args.targets, args.marker_expression),
        set(inventory),
        shards,
        f"{workflow}:{job_id}",
        groups if job_id == "integration-tests-shard" else None,
    )


@pytest.mark.xdist_group(name="ci_topology_full_collection")
@pytest.mark.parametrize(
    "shard_count", range(1, PLANNED_SHARD_COUNTS["integration-tests-shard"] + 1)
)
def test_integration_shards_preserve_selection_and_groups_at_each_planned_count(
    full_collection: tuple[dict[str, list[str]], dict[str, str]], shard_count: int
) -> None:
    inventory, groups = full_collection
    args, shards = _job_shards("ci-integration.yml", "integration-tests-shard", shard_count)
    _assert_shard_entries_partition(
        _selected_nodes(inventory, args.targets, args.marker_expression),
        set(inventory),
        shards,
        f"ci-integration.yml:integration-tests-shard:{shard_count}",
        groups,
    )


# Merge-time integration shards (#6505): seconds measured on real shards (--cov, -n 4),
# the step cap they must finish well inside, and the measured job overhead past the
# pytest wall (median of 48 measured shards in the runs the measured file records).
INTEGRATION_MEASURED_DURATIONS = ".github/ci-durations/linux-x86_64-merge-queue.json"
INTEGRATION_CAP_FRACTION = 0.8
INTEGRATION_WORKERS = 4
INTEGRATION_OVERHEAD_SECONDS = 75


def _xdist_group(rest: str) -> str | None:
    """The ``@<group>`` xdist appends to a node ID; an ``@`` inside its parameters is not one."""
    tail = rest[rest.rfind("]") + 1 :]
    return tail.rpartition("@")[2] if "@" in tail else None


def _entry_measured(entry: str, durations: Mapping[str, float]) -> bool:
    """Whether any measured node duration belongs to the split selector *entry*."""
    return any(
        node == entry or node.startswith((entry + "::", entry + "[", entry + "@"))
        for node in durations
    )


def _integration_shard_loads(
    plan: ci_sharding.FilePartition,
    durations: Mapping[str, float],
    sources: Mapping[str, str],
) -> list[tuple[float, float]]:
    """Each shard's serial seconds as the planner counts them (split-module residuals
    and nightly-only weights included) and its longest serial unit.

    Measured node durations give one test or the summed tests of one xdist group.
    A shard entry with no measured node durations keeps the planner's fallback
    cost: its share of the module weight as one test (a split selector, or a
    module divided by its top-level tests), or, for a module that names an xdist
    group, the whole module added to that group's serial sum.
    """
    weights = ci_sharding.module_weights(list(sources), durations)
    entry_totals = ci_sharding.entry_weights(durations)
    node_measured = {node.partition("::")[0] for node in durations if "::" in node}
    split = Counter(
        entry.partition("::")[0] for shard in plan.shards for entry in shard if "::" in entry
    )
    split_entries = [entry for shard in plan.shards for entry in shard if "::" in entry]
    residual = {
        module: max(
            weights.get(module, 0.0)
            - sum(entry_totals.get(e, 0.0) for e in split_entries if e.startswith(module + "::")),
            0.0,
        )
        / count
        for module, count in split.items()
    }
    loads = []
    for shard, seconds in zip(plan.shards, plan.seconds, strict=True):
        entries = set(shard)
        tests: list[float] = []
        groups: dict[str, float] = defaultdict(float)
        for node, node_seconds in durations.items():
            module, _, rest = node.partition("::")
            top = re.split(r"::|\[|@", rest, maxsplit=1)[0]
            if not rest or (module not in entries and f"{module}::{top}" not in entries):
                continue
            group = _xdist_group(rest)
            if group:
                groups[group] += node_seconds
            else:
                tests.append(node_seconds)
        for entry in sorted(entries):
            module = entry.partition("::")[0]
            if module in node_measured:
                if "::" in entry and not _entry_measured(entry, durations):
                    # An unmeasured selector of a split, partly measured module
                    # carries the planner's share of the unmeasured remainder.
                    tests.append(residual[module])
                continue
            source = sources.get(module, "")
            module_seconds = weights.get(module, entry_totals.get(module, 0.0))
            names = sorted(set(ci_sharding._GROUP_NAME.findall(source)))
            if names:
                groups[names[0]] += module_seconds
            elif "::" in entry:
                tests.append(module_seconds / split[module])
            else:
                tests.append(module_seconds / max(len(ci_sharding.top_level_tests(source)), 1))
        loads.append((seconds, max([0.0, *tests, *groups.values()])))
    return loads


def _assert_integration_shard_budget(
    loads: Sequence[tuple[float, float]], timeout_minutes: int
) -> None:
    """Every shard's projected wall (pole, then the rest over its workers) fits the cap."""
    budget = INTEGRATION_CAP_FRACTION * timeout_minutes * 60
    walls = [
        ci_sharding.projected_wall(serial, pole, INTEGRATION_WORKERS) + INTEGRATION_OVERHEAD_SECONDS
        for serial, pole in loads
    ]
    worst = max(range(len(walls)), key=walls.__getitem__)
    assert walls[worst] <= budget, (
        f"integration shard {worst + 1} is expected to take {walls[worst]:.0f}s, over "
        f"{budget:.0f}s ({INTEGRATION_CAP_FRACTION:.0%} of {timeout_minutes} minutes); "
        f"re-measure {INTEGRATION_MEASURED_DURATIONS} or cut its slowest test's cost"
    )


def test_integration_shards_fit_their_timeout() -> None:
    """#6505: the merge-time plan, weighed by the durations it balanced, fits the step cap."""
    workflow = load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW)
    step = workflow_step(
        workflow_job(workflow, MERGE_GROUP_INTEGRATION_JOB), MERGE_GROUP_INTEGRATION_STEP
    )
    args, plan, durations = _job_plan("ci-integration.yml", MERGE_GROUP_INTEGRATION_JOB)
    sources = ci_sharding.select_test_modules(args.targets, args.marker_expression, REPO_ROOT)
    _assert_integration_shard_budget(
        _integration_shard_loads(plan, durations, sources), int(step["timeout-minutes"])
    )


@pytest.mark.parametrize(
    "loads",
    [
        [(3000.0, 100.0)] * 23 + [(5000.0, 200.0)],
        [(2000.0, 0.0)] * 23 + [(1200.0, 1150.0)],
    ],
)
def test_integration_shard_budget_overrun_fails(loads: list[tuple[float, float]]) -> None:
    with pytest.raises(AssertionError, match="integration shard 24"):
        _assert_integration_shard_budget(loads, 25)


_TWO_TESTS = "def test_x():\n    pass\n\n\ndef test_y():\n    pass\n"
_ONE_TEST = "def test_z():\n    pass\n"


@pytest.mark.parametrize(
    ("nightly", "measured"),
    [
        # A split module's folded short tests: only its module total carries their cost.
        (
            {},
            {
                "tests/integration/test_a.py": 12000.0,
                "tests/integration/test_a.py::test_x": 1.0,
                "tests/integration/test_b.py::test_z": 1.0,
            },
        ),
        # A module the measured seed does not cover keeps its nightly weight.
        (
            {"tests/integration/test_b.py::test_z": 6000.0},
            {
                "tests/integration/test_a.py::test_x": 1.0,
                "tests/integration/test_a.py::test_y": 1.0,
            },
        ),
    ],
    ids=["split-module-residual", "nightly-only-module"],
)
def test_integration_shard_budget_counts_what_the_planner_counts(
    nightly: dict[str, float], measured: dict[str, float]
) -> None:
    durations = ci_sharding.merge_time_durations(nightly, measured)
    sources = {"tests/integration/test_a.py": _TWO_TESTS, "tests/integration/test_b.py": _ONE_TEST}
    plan = ci_sharding.partition_modules(sources, 2, durations)
    with pytest.raises(AssertionError, match="integration shard"):
        _assert_integration_shard_budget(_integration_shard_loads(plan, durations, sources), 25)


_GROUPED = (
    'import pytest\n\npytestmark = pytest.mark.xdist_group(name="g")\n\n\n'
    "def test_p():\n    pass\n\n\ndef test_q():\n    pass\n"
)


def test_an_at_sign_in_a_parameter_id_is_not_an_xdist_group() -> None:
    durations = {
        "tests/integration/test_a.py::test_x[a@1.1.0]": 700.0,
        "tests/integration/test_a.py::test_x[b@1.1.0]": 700.0,
    }
    sources = {"tests/integration/test_a.py": _TWO_TESTS}
    plan = ci_sharding.partition_modules(sources, 1, durations)

    assert _integration_shard_loads(plan, durations, sources) == [(1400.0, 700.0)]


@pytest.mark.parametrize("measured", [True, False], ids=["module-total", "nightly-only"])
def test_a_grouped_module_without_group_nodes_keeps_its_serial_pole(measured: bool) -> None:
    """A grouped module known only by its module total runs serially at that weight,
    beside a measured module in the same shard."""
    grouped = {"tests/integration/test_g.py": 3000.0}
    other = {"tests/integration/test_b.py::test_z": 10.0}
    durations = ci_sharding.merge_time_durations(
        {} if measured else grouped, {**other, **grouped} if measured else other
    )
    sources = {"tests/integration/test_g.py": _GROUPED, "tests/integration/test_b.py": _ONE_TEST}
    plan = ci_sharding.partition_modules(sources, 1, durations)

    assert _integration_shard_loads(plan, durations, sources) == [(3010.0, 3000.0)]
    with pytest.raises(AssertionError, match="integration shard 1"):
        _assert_integration_shard_budget(_integration_shard_loads(plan, durations, sources), 25)


@pytest.mark.xdist_group(name="ci_topology_full_collection")
def test_windows_unit_shard_file_lists_match_full_collection(
    full_collection: tuple[dict[str, list[str]], dict[str, str]],
) -> None:
    from scripts.ci_selections import selection_roots

    inventory, _groups = full_collection
    _assert_shard_entries_partition(
        _selected_nodes(inventory, selection_roots("windows-unit"), None),
        set(inventory),
        _windows_unit_shards(),
        "ci_selections:windows-unit",
    )


@pytest.mark.parametrize(("workflow", "job_id"), SHARD_FILE_LIST_JOBS)
def test_sharded_jobs_run_their_file_list(workflow: str, job_id: str) -> None:
    """The pytest step runs the emitted list, never a whole root or a node-level re-shard."""
    job = workflow_job(load_workflow(REPO_ROOT / ".github/workflows" / workflow), job_id)
    emitter = shard_file_list_args(workflow_step(job, SHARD_SELECT_STEP))
    assert emitter[emitter.index("--out") + 1] == SHARD_FILE_LIST
    runs = [
        (step, tokens)
        for step in _run_steps(job)
        for tokens in (shell_commands(step) if "run" in step else [])
        if "pytest" in tokens or "./scripts/test-integration.sh" in tokens
    ]
    assert len(runs) == 1, f"{job_id} must run one sharded pytest command"
    step, tokens = runs[0]
    if "pytest" in tokens:
        targets = [
            token
            for token in tokens[tokens.index("pytest") + 1 :]
            if token.startswith(("tests", "@"))
        ]
        extra = tokens
    else:
        targets = [step["env"]["PYTEST_TARGETS"]]
        extra = str(step["env"].get("PYTEST_EXTRA_ARGS", "")).split()
    assert targets == [f"@{SHARD_FILE_LIST}"], f"{job_id} must pass only its shard file list"
    assert not any(
        flag in extra for flag in ("--shard-count", "--shard-index", "--splits", "--group")
    )


@pytest.mark.parametrize(
    "drift", ["dropped-file", "dropped-test", "two-shards", "missing-node", "empty-shard"]
)
def test_shard_file_list_drift_fails(drift: str) -> None:
    selected = {"tests/a.py::t", "tests/b.py::T::t[1]", "tests/c.py::u"}
    collected = {*selected, "tests/b.py::Other::t"}
    baseline = [["tests/a.py", "tests/b.py::T"], ["tests/c.py"]]
    _assert_shard_entries_partition(selected, collected, baseline, "baseline")
    shards = deepcopy(baseline)
    if drift == "dropped-file":
        shards[1] = ["tests/d.py"]
    elif drift == "dropped-test":
        shards[0][1] = "tests/b.py::Other"
    elif drift == "two-shards":
        shards[1].append("tests/a.py")
    elif drift == "missing-node":
        shards[1].append("tests/c.py::gone")
    else:
        shards.append([])
    with pytest.raises(AssertionError):
        _assert_shard_entries_partition(selected, collected, shards, "drift")


def test_integration_shards_cannot_split_a_collected_xdist_group() -> None:
    selected = {"tests/a.py::test_a", "tests/b.py::test_b", "tests/c.py::test_c"}
    groups = {"tests/a.py::test_a": "home", "tests/b.py::test_b": "home"}
    _assert_shard_entries_partition(
        selected, selected, [["tests/a.py", "tests/b.py"], ["tests/c.py"]], "same", groups
    )
    with pytest.raises(AssertionError, match="xdist groups span shards"):
        _assert_shard_entries_partition(
            selected, selected, [["tests/a.py"], ["tests/b.py", "tests/c.py"]], "split", groups
        )


# ---------------------------------------------------------------------------
# Merge-time gate liveness (#4116): merge-gate.yml's merge_group
# EXPECTED_CHECKS is the merge-time authority. Every name it waits for must
# be produced by a job that actually runs on merge_group, ci-integration.yml
# must shard with the build-release planner and stay secret-safe, the global
# coverage floor must gate the merge, and a scheduled alarm must fail when
# main moves without the queue.
# ---------------------------------------------------------------------------
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
MERGE_GATE_WAIT_STEP = "Wait for all required checks"
MERGE_GROUP_EVENT = "merge_group"
# workflow_call: merge-train.yml runs Tier 2 on write-access queue/* refs (#4574).
MERGE_TIME_TRIGGERS = frozenset(
    {MERGE_GROUP_EVENT, "workflow_dispatch", "pull_request", "workflow_call"}
)
MERGE_TIME_PLAN_JOB = "integration-plan"
MERGE_TIME_NETWORK_JOB = "integration-network"
MERGE_TIME_CODEX_JOB = "codex-native-plugin"
MERGE_TIME_FAN_IN_JOB = "integration-tests"
MERGE_TIME_PLAN_STEP = "Plan shards"
MERGE_TIME_NETWORK_STEP = "Run network-dependent integration tests"
MERGE_TIME_SHARD_MATRIX = "${{ fromJSON(needs.integration-plan.outputs.shards) }}"
MERGE_TIME_SHARD_COUNT = "--shard-count ${{ needs.integration-plan.outputs.count }}"
MERGE_TIME_MAX_SHARDS = "24"
PLANNER_MARK_ENV = ("HERMETIC_MARK_EXPR", "NETWORK_MARK_EXPR")
GLOBAL_COVERAGE_CHECK = "Coverage Combine (Linux)"
GLOBAL_COVERAGE_JOB = "coverage-combine"
GLOBAL_COVERAGE_STEP = "Enforce unit coverage gate"
FRESHNESS_WORKFLOW = "merge-queue-freshness.yml"
FRESHNESS_JOB = "freshness"
FRESHNESS_STEP = "Require a recent merge_group run"
FRESHNESS_SCRIPT = "scripts/merge_queue_freshness.py"
FRESHNESS_WINDOW_DAYS = "3"
_EXPECTED_CHECKS_EXPRESSION = re.compile(
    r"^\$\{\{\s*github\.event_name == 'merge_group' && '([^']+)' \|\| "
    r"contains\(github\.event\.pull_request\.labels\.\*\.name, 'full-integration'\) "
    r"&& '([^']+)' \|\| '([^']+)'\s*\}\}$"
)
_MATRIX_REFERENCE = re.compile(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}")


def _expected_checks(merge_gate: WorkflowNode) -> dict[str, tuple[str, ...]]:
    """Split merge-gate.yml's EXPECTED_CHECKS into its two event contexts."""
    wait_step = workflow_step(workflow_job(merge_gate, "gate"), MERGE_GATE_WAIT_STEP)
    expression = wait_step["env"]["EXPECTED_CHECKS"]
    match = _EXPECTED_CHECKS_EXPRESSION.match(str(expression).strip())
    assert match, f"EXPECTED_CHECKS must branch on merge_group explicitly: {expression!r}"
    contexts = {
        MERGE_GROUP_EVENT: tuple(name.strip() for name in match.group(1).split(",")),
        "pull_request_labeled": tuple(name.strip() for name in match.group(2).split(",")),
        "pull_request": tuple(name.strip() for name in match.group(3).split(",")),
    }
    for event, names in contexts.items():
        assert all(names), f"{event} EXPECTED_CHECKS contains an empty name"
        duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
        assert not duplicates, f"{event} EXPECTED_CHECKS repeats {duplicates}"
    return contexts


def _workflow_events(workflow: WorkflowNode) -> frozenset[str]:
    triggers = workflow.get("on")
    if isinstance(triggers, str):
        return frozenset({triggers})
    if isinstance(triggers, list):
        return frozenset(str(event) for event in triggers)
    if isinstance(triggers, dict):
        return frozenset(str(event) for event in triggers)
    return frozenset()


def _runs_on_merge_group(job: WorkflowNode) -> bool:
    """Only conditions known to let the job run on merge_group count.

    No condition, `always()`, the `full-integration` label gate, or
    `always() && (<label gate>)`. Anything else (`${{ false }}`,
    `github.event_name == 'workflow_dispatch'`, an unknown expression) is not
    a merge_group producer, because a skipped check would still pass the gate.
    """
    return _job_condition(job) in {
        "",
        "always()",
        FULL_INTEGRATION_GATE,
        f"always() && ({FULL_INTEGRATION_GATE})",
    }


def _job_condition(job: WorkflowNode) -> str:
    """A job's `if:` with any `${{ }}` expression wrapper removed."""
    condition = str(job.get("if", "")).strip()
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    return condition


def _runs_unconditionally(job: WorkflowNode) -> bool:
    """No condition or `always()`: the job runs for every PR and merge group."""
    return _job_condition(job) in {"", "always()"}


def _check_names(job_id: str, job: WorkflowNode) -> tuple[str, ...]:
    """Expand a job's check-run names over a static matrix; dynamic ones expand to nothing."""
    name = str(job.get("name", job_id))
    references = _MATRIX_REFERENCE.findall(name)
    if not references:
        return (name,)
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return ()
    values: list[list[object]] = []
    for reference in references:
        axis = matrix.get(reference)
        if not isinstance(axis, list):
            return ()
        values.append(axis)
    names = []
    for combination in product(*values):
        rendered = name
        for reference, value in zip(references, combination, strict=True):
            rendered = _MATRIX_REFERENCE.sub(
                lambda m, ref=reference, val=value: str(val) if m.group(1) == ref else m.group(0),
                rendered,
            )
        names.append(rendered)
    return tuple(names)


def _merge_group_producers(
    workflows: dict[str, WorkflowNode],
) -> dict[str, list[str]]:
    """Every check-run name a merge_group event produces, with its producers."""
    producers: dict[str, list[str]] = {}
    for workflow_name, workflow in sorted(workflows.items()):
        if MERGE_GROUP_EVENT not in _workflow_events(workflow):
            continue
        jobs = workflow.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_id, job in jobs.items():
            if not isinstance(job, dict) or not _runs_on_merge_group(job):
                continue
            for check_name in _check_names(job_id, job):
                producers.setdefault(check_name, []).append(f"{workflow_name}:{job_id}")
    return producers


def _assert_merge_group_checks_are_produced(
    merge_gate: WorkflowNode, workflows: dict[str, WorkflowNode]
) -> None:
    """The merge-time gate may only wait for checks merge_group really runs."""
    contexts = _expected_checks(merge_gate)
    merge_time = contexts[MERGE_GROUP_EVENT]
    producers = _merge_group_producers(workflows)
    assert "gate" not in merge_time, "the gate would deadlock waiting for itself"
    missing = sorted(name for name in merge_time if name not in producers)
    assert not missing, (
        f"merge_group EXPECTED_CHECKS waits for checks no merge_group job produces: {missing}"
    )
    ambiguous = {name: producers[name] for name in merge_time if len(producers[name]) > 1}
    assert not ambiguous, f"merge_group checks produced by more than one job: {ambiguous}"
    weaker = sorted(
        (set(contexts["pull_request"]) | set(contexts["pull_request_labeled"])) - set(merge_time)
    )
    assert not weaker, f"PR-time required checks missing from the merge-time gate: {weaker}"


def _assert_merge_time_integration_authority(
    integration: WorkflowNode, release: WorkflowNode
) -> None:
    """ci-integration.yml shards with the build-release planner on merge_group."""
    events = _workflow_events(integration)
    assert events == MERGE_TIME_TRIGGERS, (
        f"ci-integration.yml must trigger on exactly {sorted(MERGE_TIME_TRIGGERS)}; "
        f"got {sorted(events)} (secrets must never reach pull_request code)"
    )
    for key in PLANNER_MARK_ENV:
        assert integration["env"][key] == release["env"][key], (
            f"{key} must match build-release.yml so both lanes partition the same corpus"
        )

    plan_step = workflow_step(workflow_job(integration, MERGE_TIME_PLAN_JOB), MERGE_TIME_PLAN_STEP)
    plan = " ".join(shell_tokens(plan_step))
    for needle in (
        "-p scripts.ci_sharding",
        "--shard-plan-out",
        "--shard-workers 4",
        f"--shard-max {MERGE_TIME_MAX_SHARDS}",
        "-m $HERMETIC_MARK_EXPR",
    ):
        assert needle in plan, f"merge-time shard plan lost {needle!r}"

    shard_job = workflow_job(integration, MERGE_GROUP_INTEGRATION_JOB)
    assert shard_job["strategy"]["matrix"]["shard"] == MERGE_TIME_SHARD_MATRIX
    assert MERGE_TIME_PLAN_JOB in shard_job["needs"]
    shard_step = workflow_step(shard_job, MERGE_GROUP_INTEGRATION_STEP)
    shard_env = effective_env(integration, shard_job, shard_step)
    assert shard_env["PYTEST_MARK_EXPR"] == release["env"]["HERMETIC_MARK_EXPR"]
    assert shard_env["PYTEST_TARGETS"] == "@shard-files.txt"
    shard_args = " ".join(str(shard_env["PYTEST_EXTRA_ARGS"]).split())
    select_args = " ".join(shard_file_list_args(workflow_step(shard_job, SHARD_SELECT_STEP)))
    for needle in (
        MERGE_TIME_SHARD_COUNT.replace("${{ ", "${{").replace(" }}", "}}"),
        "--shard-index ${{matrix.shard}}",
        "--shard-durations shard-plan/merge-queue.json",
        "-m $HERMETIC_MARK_EXPR",
    ):
        assert needle in select_args, f"merge-time shard selection lost {needle!r}"
    for needle in ("--cov", "-n 4", "--dist loadgroup"):
        assert needle in shard_args, f"merge-time shard lost {needle!r}"

    network_job = workflow_job(integration, MERGE_TIME_NETWORK_JOB)
    network_step = workflow_step(network_job, MERGE_TIME_NETWORK_STEP)
    network_env = effective_env(integration, network_job, network_step)
    assert network_env["PYTEST_MARK_EXPR"] == release["env"]["NETWORK_MARK_EXPR"]

    fan_in = workflow_job(integration, MERGE_TIME_FAN_IN_JOB)
    assert str(fan_in.get("if", "")).startswith("always() && ")
    integration_lanes = (
        MERGE_TIME_PLAN_JOB,
        MERGE_GROUP_INTEGRATION_JOB,
        MERGE_TIME_NETWORK_JOB,
        MERGE_TIME_CODEX_JOB,
    )
    assert set(fan_in["needs"]) >= set(integration_lanes)
    aggregate = workflow_step(fan_in, "Aggregate shard results")
    for job_id in integration_lanes:
        assert f"needs.{job_id}.result" in str(aggregate["run"]), (
            f"the integration fan-in ignores {job_id}"
        )


def _assert_global_coverage_floor_gates_merge(merge_gate: WorkflowNode, ci: WorkflowNode) -> None:
    """The pyproject.toml floor is enforced by a check the merge-time gate requires."""
    with PYPROJECT.open("rb") as handle:
        floor = tomllib.load(handle)["tool"]["coverage"]["report"]["fail_under"]
    assert GLOBAL_COVERAGE_CHECK in _expected_checks(merge_gate)[MERGE_GROUP_EVENT]
    job = workflow_job(ci, GLOBAL_COVERAGE_JOB)
    assert job["name"] == GLOBAL_COVERAGE_CHECK
    step = workflow_step(job, GLOBAL_COVERAGE_STEP)
    assert_exact_command(
        shell_commands(step),
        ["coverage", "report", f"--fail-under={floor}"],
        label=GLOBAL_COVERAGE_STEP,
    )


def _assert_merge_queue_freshness_alarm(freshness: WorkflowNode) -> None:
    """A schedule fails when main moves but no merge_group run completed."""
    assert {"schedule", "workflow_dispatch"} <= _workflow_events(freshness)
    job = workflow_job(freshness, FRESHNESS_JOB)
    assert_unconditional(job, label=FRESHNESS_JOB)
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    step = workflow_step(job, FRESHNESS_STEP)
    assert_unconditional(step, label=FRESHNESS_STEP)
    assert "continue-on-error" not in step
    assert_exact_command(shell_commands(step), ["python3", FRESHNESS_SCRIPT], label=FRESHNESS_STEP)
    env = effective_env(freshness, job, step)
    assert env["WINDOW_DAYS"] == FRESHNESS_WINDOW_DAYS
    assert env["BRANCH"] == "main"


def _load_workflows() -> dict[str, WorkflowNode]:
    return {path.name: load_workflow(path) for path in sorted(WORKFLOWS_DIR.glob("*.yml"))}


@pytest.fixture(scope="module")
def repository_workflows() -> dict[str, WorkflowNode]:
    return _load_workflows()


def test_merge_group_expected_checks_are_produced_by_merge_group_jobs(
    repository_workflows: dict[str, WorkflowNode],
) -> None:
    _assert_merge_group_checks_are_produced(
        repository_workflows["merge-gate.yml"], repository_workflows
    )


SPEC_WORKFLOW = "spec-conformance.yml"
SPEC_REQUIRED_CHECKS = (
    "Spec conformance gate",
    "Spec tests (1/3)",
    "Spec tests (2/3)",
    "Spec tests (3/3)",
)
NEVER_REQUIRED_CHECKS = (
    "Check conformance statement",
    "Architecture Scaling (Linux)",
    "Architecture Equivalence (Linux)",
)
# workflow_call: merge-train.yml runs the spec checks on queue/* refs (#4574).
SPEC_EVENTS = frozenset({"pull_request", MERGE_GROUP_EVENT, "workflow_call"})


def _with_expected_checks(merge_gate: WorkflowNode, contexts: dict[str, tuple[str, ...]]) -> None:
    wait_step = workflow_step(workflow_job(merge_gate, "gate"), MERGE_GATE_WAIT_STEP)
    merge_time, labeled, unlabeled = (
        ",".join(contexts[key])
        for key in (MERGE_GROUP_EVENT, "pull_request_labeled", "pull_request")
    )
    wait_step["env"]["EXPECTED_CHECKS"] = (
        f"${{{{ github.event_name == 'merge_group' && '{merge_time}' || "
        "contains(github.event.pull_request.labels.*.name, 'full-integration') "
        f"&& '{labeled}' || '{unlabeled}' }}}}"
    )


def _assert_spec_checks_gate_every_context(merge_gate: WorkflowNode, spec: WorkflowNode) -> None:
    """The gate requires the spec checks everywhere, and nothing can filter them out."""
    for context, names in _expected_checks(merge_gate).items():
        missing = [name for name in SPEC_REQUIRED_CHECKS if name not in names]
        assert not missing, f"{context} EXPECTED_CHECKS does not require {missing}"
        listed = [name for name in NEVER_REQUIRED_CHECKS if name in names]
        assert not listed, f"{context} EXPECTED_CHECKS must not require {listed}"
    triggers = spec.get("on")
    assert isinstance(triggers, dict) and set(triggers) == SPEC_EVENTS, triggers
    for event in sorted(SPEC_EVENTS):
        config = triggers[event] or {}
        filtered = sorted(key for key in ("paths", "paths-ignore") if key in config)
        assert not filtered, f"{SPEC_WORKFLOW} {event} is filtered by {filtered}"
    producers: dict[str, list[str]] = {}
    for job_id, job in spec["jobs"].items():
        for name in _check_names(job_id, job):
            producers.setdefault(name, []).append(job_id)
    for name in SPEC_REQUIRED_CHECKS:
        jobs = producers.get(name, [])
        assert len(jobs) == 1, f"{name} must come from exactly one {SPEC_WORKFLOW} job: {jobs}"
        assert _runs_unconditionally(spec["jobs"][jobs[0]]), f"{name} is conditional: {jobs[0]}"


def test_spec_conformance_checks_gate_every_context(
    repository_workflows: dict[str, WorkflowNode],
) -> None:
    _assert_spec_checks_gate_every_context(
        repository_workflows["merge-gate.yml"], repository_workflows[SPEC_WORKFLOW]
    )


@pytest.mark.parametrize("context", [MERGE_GROUP_EVENT, "pull_request_labeled", "pull_request"])
@pytest.mark.parametrize("dropped", SPEC_REQUIRED_CHECKS)
def test_spec_check_dropped_from_a_context_fails(
    mutable_workflows: dict[str, WorkflowNode], context: str, dropped: str
) -> None:
    merge_gate = mutable_workflows["merge-gate.yml"]
    contexts = _expected_checks(merge_gate)
    contexts[context] = tuple(name for name in contexts[context] if name != dropped)
    _with_expected_checks(merge_gate, contexts)

    with pytest.raises(AssertionError, match="does not require"):
        _assert_spec_checks_gate_every_context(merge_gate, mutable_workflows[SPEC_WORKFLOW])


@pytest.mark.parametrize(
    "mutation",
    [
        "paths",
        "paths-ignore",
        "conditional-shard",
        "label-gated-shard",
        "wrapped-label-gated-gate",
        "duplicate-producer",
        "statement",
    ],
)
def test_spec_gate_drift_fails(mutable_workflows: dict[str, WorkflowNode], mutation: str) -> None:
    merge_gate = mutable_workflows["merge-gate.yml"]
    spec = mutable_workflows[SPEC_WORKFLOW]
    if mutation in ("paths", "paths-ignore"):
        spec["on"]["pull_request"][mutation] = ["tests/**"]
    elif mutation == "conditional-shard":
        spec["jobs"]["spec-2"]["if"] = "github.event_name == 'merge_group'"
    elif mutation == "label-gated-shard":
        spec["jobs"]["spec-2"]["if"] = FULL_INTEGRATION_GATE
    elif mutation == "wrapped-label-gated-gate":
        gate_id = next(
            job_id
            for job_id, job in spec["jobs"].items()
            if "Spec conformance gate" in _check_names(job_id, job)
        )
        spec["jobs"][gate_id]["if"] = f"${{{{ always() && ({FULL_INTEGRATION_GATE}) }}}}"
    elif mutation == "duplicate-producer":
        spec["jobs"]["spec-4"] = deepcopy(spec["jobs"]["spec-3"])
    else:
        contexts = _expected_checks(merge_gate)
        contexts["pull_request"] = (*contexts["pull_request"], "Check conformance statement")
        _with_expected_checks(merge_gate, contexts)

    with pytest.raises(AssertionError):
        _assert_spec_checks_gate_every_context(merge_gate, spec)


def test_merge_time_integration_uses_the_release_planner(
    repository_workflows: dict[str, WorkflowNode],
) -> None:
    _assert_merge_time_integration_authority(
        repository_workflows["ci-integration.yml"], repository_workflows["build-release.yml"]
    )


def test_global_coverage_floor_gates_the_merge(
    repository_workflows: dict[str, WorkflowNode],
) -> None:
    _assert_global_coverage_floor_gates_merge(
        repository_workflows["merge-gate.yml"], repository_workflows["ci.yml"]
    )


def test_merge_queue_freshness_alarm_is_scheduled(
    repository_workflows: dict[str, WorkflowNode],
) -> None:
    _assert_merge_queue_freshness_alarm(repository_workflows[FRESHNESS_WORKFLOW])


@pytest.fixture
def mutable_workflows(repository_workflows: dict[str, WorkflowNode]) -> dict[str, WorkflowNode]:
    return deepcopy(repository_workflows)


def _gate_merge_time_checks(workflows: dict[str, WorkflowNode], names: str) -> None:
    wait_step = workflow_step(
        workflow_job(workflows["merge-gate.yml"], "gate"), MERGE_GATE_WAIT_STEP
    )
    contexts = _expected_checks(workflows["merge-gate.yml"])
    labeled = ",".join(contexts["pull_request_labeled"])
    unlabeled = ",".join(contexts["pull_request"])
    wait_step["env"]["EXPECTED_CHECKS"] = (
        f"${{{{ github.event_name == 'merge_group' && '{names}' || "
        "contains(github.event.pull_request.labels.*.name, 'full-integration') "
        f"&& '{labeled}' || '{unlabeled}' }}}}"
    )


def test_merge_group_check_without_a_producer_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    merge_time = _expected_checks(mutable_workflows["merge-gate.yml"])[MERGE_GROUP_EVENT]
    _gate_merge_time_checks(mutable_workflows, ",".join((*merge_time, "Phantom Check (Linux)")))

    with pytest.raises(AssertionError, match="no merge_group job produces"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


def test_merge_group_check_from_a_pull_request_only_workflow_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    del mutable_workflows["ci-integration.yml"]["on"][MERGE_GROUP_EVENT]

    with pytest.raises(AssertionError, match="no merge_group job produces"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


def test_merge_group_check_skipped_by_a_job_condition_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    job = workflow_job(mutable_workflows["ci-integration.yml"], "release-validation")
    job["if"] = "github.event_name == 'workflow_dispatch'"

    with pytest.raises(AssertionError, match="no merge_group job produces"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


@pytest.mark.parametrize("condition", ["${{ false }}", "false", "github.repository == 'x/y'"])
def test_merge_group_check_from_an_always_false_producer_fails(
    mutable_workflows: dict[str, WorkflowNode], condition: str
) -> None:
    workflow_job(mutable_workflows["ci-integration.yml"], "release-validation")["if"] = condition

    with pytest.raises(AssertionError, match="no merge_group job produces"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


def test_merge_group_check_from_a_dynamic_matrix_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    merge_time = _expected_checks(mutable_workflows["merge-gate.yml"])[MERGE_GROUP_EVENT]
    shard_check = "Integration Tests Shard 1 (Linux)"
    _gate_merge_time_checks(mutable_workflows, ",".join((*merge_time, shard_check)))

    with pytest.raises(AssertionError, match="no merge_group job produces"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


def test_merge_group_check_with_two_producers_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    jobs = mutable_workflows["ci-integration.yml"]["jobs"]
    jobs["shadow-build"] = deepcopy(jobs["build"])

    with pytest.raises(AssertionError, match="more than one job"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


def test_pr_time_check_missing_from_merge_time_gate_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    merge_time = _expected_checks(mutable_workflows["merge-gate.yml"])[MERGE_GROUP_EVENT]
    _gate_merge_time_checks(
        mutable_workflows, ",".join(name for name in merge_time if name != "APM Self-Check")
    )

    with pytest.raises(AssertionError, match="PR-time required checks missing"):
        _assert_merge_group_checks_are_produced(
            mutable_workflows["merge-gate.yml"], mutable_workflows
        )


@pytest.mark.parametrize("event", ["pull_request_target", "push"])
def test_merge_time_integration_secret_reaching_trigger_fails(
    mutable_workflows: dict[str, WorkflowNode], event: str
) -> None:
    mutable_workflows["ci-integration.yml"]["on"][event] = {"branches": ["main"]}

    with pytest.raises(AssertionError, match="must trigger on exactly"):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


def test_merge_time_integration_without_dispatch_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    del mutable_workflows["ci-integration.yml"]["on"]["workflow_dispatch"]

    with pytest.raises(AssertionError, match="must trigger on exactly"):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


def test_merge_time_static_shard_matrix_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    job = workflow_job(mutable_workflows["ci-integration.yml"], MERGE_GROUP_INTEGRATION_JOB)
    job["strategy"]["matrix"]["shard"] = [1, 2, 3, 4]

    with pytest.raises(AssertionError):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


@pytest.mark.parametrize("drift", ["target", "durations", "marker", "index"])
def test_merge_time_file_shard_selection_drift_fails(
    mutable_workflows: dict[str, WorkflowNode], drift: str
) -> None:
    job = workflow_job(mutable_workflows["ci-integration.yml"], MERGE_GROUP_INTEGRATION_JOB)
    if drift == "target":
        workflow_step(job, MERGE_GROUP_INTEGRATION_STEP)["env"]["PYTEST_TARGETS"] = (
            "tests/integration"
        )
    else:
        step = workflow_step(job, SHARD_SELECT_STEP)
        old = {
            "durations": "shard-plan/merge-queue.json",
            "marker": "$HERMETIC_MARK_EXPR",
            "index": "${{ matrix.shard }}",
        }[drift]
        step["run"] = step["run"].replace(old, "wrong")
    with pytest.raises(AssertionError):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


def test_merge_time_selection_drift_from_release_planner_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    mutable_workflows["ci-integration.yml"]["env"]["HERMETIC_MARK_EXPR"] = "not live"

    with pytest.raises(AssertionError, match=r"must match build-release\.yml"):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


@pytest.mark.parametrize(
    ("version", "probe_status", "expected"),
    [("codex-cli 0.118.0 \u00e9", 0, 1), ("codex-cli 0.163.0", 1, 1), ("codex-cli 0.163.0", 0, 7)],
)
def test_codex_probe_escapes_diagnostics_and_preserves_failures(
    version: str, probe_status: int, expected: int
) -> None:
    job = workflow_job(load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW), MERGE_TIME_CODEX_JOB)
    step = workflow_step(job, "Run Codex native-plugin integration tests")
    result = run_bash(
        'codex() { echo "$PROBE"; echo "$DIAGNOSTIC" >&2; return "$STATUS"; }\n'
        'uv() { echo "test runner"; return 7; }\n' + step["run"],
        env={
            **job["env"],
            **step["env"],
            "PROBE": version,
            "STATUS": str(probe_status),
            "DIAGNOSTIC": "warning \u00e9",
        },
    )
    assert result.returncode == expected
    output = result.stdout + result.stderr
    assert output.isascii() and "warning" in output
    assert ("test runner" in output) == (expected == 7)


@pytest.mark.parametrize("job_id", [MERGE_TIME_NETWORK_JOB, MERGE_TIME_CODEX_JOB])
def test_merge_time_fan_in_ignoring_an_integration_lane_fails(
    mutable_workflows: dict[str, WorkflowNode],
    job_id: str,
) -> None:
    fan_in = workflow_job(mutable_workflows["ci-integration.yml"], MERGE_TIME_FAN_IN_JOB)
    step = workflow_step(fan_in, "Aggregate shard results")
    step["run"] = step["run"].replace(f"needs.{job_id}.result", "needs.x.result")

    with pytest.raises(AssertionError, match=f"ignores {job_id}"):
        _assert_merge_time_integration_authority(
            mutable_workflows["ci-integration.yml"], mutable_workflows["build-release.yml"]
        )


def test_global_coverage_floor_drift_fails(mutable_workflows: dict[str, WorkflowNode]) -> None:
    job = workflow_job(mutable_workflows["ci.yml"], GLOBAL_COVERAGE_JOB)
    step = workflow_step(job, GLOBAL_COVERAGE_STEP)
    step["run"] = step["run"].replace("--fail-under=80", "--fail-under=70")

    with pytest.raises(AssertionError, match="must contain exact command"):
        _assert_global_coverage_floor_gates_merge(
            mutable_workflows["merge-gate.yml"], mutable_workflows["ci.yml"]
        )


def test_global_coverage_floor_dropped_from_merge_gate_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    merge_time = _expected_checks(mutable_workflows["merge-gate.yml"])[MERGE_GROUP_EVENT]
    _gate_merge_time_checks(
        mutable_workflows, ",".join(name for name in merge_time if name != GLOBAL_COVERAGE_CHECK)
    )

    with pytest.raises(AssertionError):
        _assert_global_coverage_floor_gates_merge(
            mutable_workflows["merge-gate.yml"], mutable_workflows["ci.yml"]
        )


def test_merge_queue_freshness_alarm_suppressed_fails(
    mutable_workflows: dict[str, WorkflowNode],
) -> None:
    job = workflow_job(mutable_workflows[FRESHNESS_WORKFLOW], FRESHNESS_JOB)
    workflow_step(job, FRESHNESS_STEP)["continue-on-error"] = True

    with pytest.raises(AssertionError):
        _assert_merge_queue_freshness_alarm(mutable_workflows[FRESHNESS_WORKFLOW])


# Opt-in full integration before the queue (#4116): ci-integration.yml runs on
# workflow_dispatch and on PRs labeled `full-integration`; merge-gate.yml
# requires its checks at PR time only when that label is present.
FULL_INTEGRATION_LABEL = "full-integration"
FULL_INTEGRATION_GATE = (
    "github.event_name != 'pull_request' || "
    f"contains(github.event.pull_request.labels.*.name, '{FULL_INTEGRATION_LABEL}')"
)
FULL_INTEGRATION_CHECKS = (
    "Build (Linux)",
    "Smoke Test (Linux)",
    "Integration Tests (Linux)",
    "Release Validation (Linux)",
)
_GATE_CONTEXTS = re.compile(
    r"^\$\{\{ github\.event_name == 'merge_group' && '([^']+)' \|\| "
    r"contains\(github\.event\.pull_request\.labels\.\*\.name, 'full-integration'\) "
    r"&& '([^']+)' \|\| '([^']+)' \}\}$"
)


def _integration_triggers(workflow: WorkflowNode) -> dict:
    triggers = workflow["on"]
    assert isinstance(triggers, dict)
    return triggers


def _assert_full_integration_opt_in(integration: WorkflowNode, merge_gate: WorkflowNode) -> None:
    triggers = _integration_triggers(integration)
    assert set(triggers) == MERGE_TIME_TRIGGERS, sorted(triggers)
    assert triggers["pull_request"] == {
        "branches": ["main"],
        "types": ["labeled", "synchronize", "reopened"],
    }
    for job_id, job in integration["jobs"].items():
        condition = str(job.get("if", ""))
        assert FULL_INTEGRATION_GATE in condition, (
            f"{job_id} must be skipped on PRs without the {FULL_INTEGRATION_LABEL} label"
        )

    wait = workflow_step(workflow_job(merge_gate, "gate"), "Wait for all required checks")
    match = _GATE_CONTEXTS.match(str(wait["env"]["EXPECTED_CHECKS"]))
    assert match, "EXPECTED_CHECKS must branch on merge_group, then on the label"
    merge_time, labeled, unlabeled = (
        tuple(name.strip() for name in group.split(",")) for group in match.groups()
    )
    assert not set(FULL_INTEGRATION_CHECKS) & set(unlabeled)
    assert labeled == (*unlabeled, *FULL_INTEGRATION_CHECKS)
    assert set(FULL_INTEGRATION_CHECKS) <= set(merge_time)


def test_ci_integration_can_be_dispatched() -> None:
    integration = load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW)
    assert "workflow_dispatch" in _integration_triggers(integration)


def test_full_integration_label_runs_and_gates_only_labeled_prs() -> None:
    _assert_full_integration_opt_in(
        load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW),
        load_workflow(REPO_ROOT / ".github" / "workflows" / "merge-gate.yml"),
    )


@pytest.mark.parametrize("mutation", ["ungated-job", "pull-request-target", "unlabeled-gate"])
def test_full_integration_opt_in_drift_fails(mutation: str) -> None:
    integration = deepcopy(load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW))
    merge_gate = deepcopy(load_workflow(REPO_ROOT / ".github" / "workflows" / "merge-gate.yml"))
    if mutation == "ungated-job":
        del integration["jobs"]["build"]["if"]
    elif mutation == "pull-request-target":
        integration["on"]["pull_request_target"] = {"branches": ["main"]}
    else:
        wait = workflow_step(workflow_job(merge_gate, "gate"), "Wait for all required checks")
        expression = str(wait["env"]["EXPECTED_CHECKS"])
        head, _, unlabeled = expression.rpartition(" || '")
        wait["env"]["EXPECTED_CHECKS"] = f"{head} || 'Build (Linux),{unlabeled}"
    with pytest.raises(AssertionError):
        _assert_full_integration_opt_in(integration, merge_gate)


def _license_review_steps(workflow: WorkflowNode) -> list[WorkflowNode]:
    job = next(iter(workflow["jobs"].values()))
    return [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/dependency-review-action@")
    ]


def _assert_license_review_retries_without_softening(workflow: WorkflowNode) -> None:
    attempts = _license_review_steps(workflow)
    assert len(attempts) == 3, "license policy check runs as exactly 3 attempts"
    assert all(step["with"] == attempts[0]["with"] for step in attempts), (
        "every attempt enforces the same license and severity policy"
    )
    *retries, final = attempts
    assert all(step.get("continue-on-error") is True for step in retries)
    assert "continue-on-error" not in final, "the last attempt must be able to fail the job"
    earlier_failed: list[str] = []
    for step in attempts:
        expected = " && ".join(["github.event_name == 'pull_request'", *earlier_failed])
        assert str(step.get("if")) == expected, (
            f"{step['id']}: runs on every pull request once every earlier attempt failed"
        )
        earlier_failed.append(f"steps.{step['id']}.outcome == 'failure'")


def test_license_review_retries_transient_failures_without_softening_policy() -> None:
    """NOTICE Drift is aggregated by the required gate; an upstream API flake must not block it."""
    workflow = load_workflow(REPO_ROOT / ".github" / "workflows" / "notice-drift.yml")
    _assert_license_review_retries_without_softening(workflow)

    softened = deepcopy(workflow)
    _license_review_steps(softened)[-1]["continue-on-error"] = True
    with pytest.raises(AssertionError):
        _assert_license_review_retries_without_softening(softened)

    weakened = deepcopy(workflow)
    _license_review_steps(weakened)[1]["with"]["fail-on-severity"] = "critical"
    with pytest.raises(AssertionError):
        _assert_license_review_retries_without_softening(weakened)

    disabled = deepcopy(workflow)
    _license_review_steps(disabled)[-1]["if"] += " && false"
    with pytest.raises(AssertionError):
        _assert_license_review_retries_without_softening(disabled)


def _assert_pr_runs_cancel_superseded_pushes_only(workflow: WorkflowNode, name: str) -> None:
    concurrency = workflow.get("concurrency")
    assert isinstance(concurrency, dict), f"{name}: a PR concurrency group is required"
    group = str(concurrency["group"])
    assert "github.event.pull_request.number" in group, f"{name}: group PR runs per PR"
    assert "github.run_id" in group, f"{name}: non-PR runs keep a unique group"
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}", (
        f"{name}: only pull_request runs may be cancelled"
    )


def test_heavy_pr_workflows_spare_the_shared_actions_api_quota() -> None:
    """Gate polling and superseded PR runs share one installation API quota."""
    workflows = REPO_ROOT / ".github" / "workflows"
    for name in ("ci.yml", "codeql.yml", SPEC_WORKFLOW):
        workflow = load_workflow(workflows / name)
        _assert_pr_runs_cancel_superseded_pushes_only(workflow, name)

        unbounded = deepcopy(workflow)
        unbounded["concurrency"]["cancel-in-progress"] = True
        with pytest.raises(AssertionError):
            _assert_pr_runs_cancel_superseded_pushes_only(unbounded, name)

    gate = load_workflow(workflows / "merge-gate.yml")
    poll = [
        step["env"]["POLL_SEC"]
        for job in gate["jobs"].values()
        for step in job.get("steps", [])
        if "POLL_SEC" in step.get("env", {})
    ]
    assert poll and all(int(value) >= 30 for value in poll), poll


def test_merge_group_only_node_is_collected_as_lifecycle_smoke(
    pytester: pytest.Pytester,
) -> None:
    """A node marked only lifecycle_merge_group is selected by -m lifecycle_smoke."""
    pytester.makeini(
        "[pytest]\nmarkers =\n"
        f"    {LIFECYCLE_SMOKE_MARKER}: smoke\n"
        f"    {LIFECYCLE_SMOKE_MERGE_GROUP_MARKER}: merge group\n"
    )
    pytester.makeconftest("from tests.conftest import pytest_collection_modifyitems\n")
    pytester.makepyfile(
        f"""
        import pytest

        @pytest.mark.{LIFECYCLE_SMOKE_MERGE_GROUP_MARKER}
        def test_merge_group_only():
            pass

        def test_unmarked():
            pass
        """
    )
    result = pytester.runpytest(
        "--collect-only", "-q", "--strict-markers", "-m", LIFECYCLE_SMOKE_FULL_EXPRESSION
    )
    result.stdout.fnmatch_lines(["*::test_merge_group_only"])
    result.stdout.no_fnmatch_line("*::test_unmarked")


def test_exactly_one_job_provisions_and_requires_codex() -> None:
    """The Codex native plugin cell runs for real in one job and cannot silently vanish (#4154).

    The lifecycle world skips that cell without a qualified Codex unless
    APM_REQUIRE_CODEX is set; exactly one job sets it, and that job installs
    Codex pinned to the production floor before running the lifecycle suite.
    """
    from apm_cli.codex_plugins.client import MINIMUM_CODEX_VERSION

    requiring: list[tuple[str, str]] = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        if path.name.endswith(".lock.yml"):
            continue
        workflow = load_workflow(path)
        for job_id, job in (workflow.get("jobs") or {}).items():
            steps = [step for step in job.get("steps") or [] if isinstance(step, dict)]
            if any(effective_env(workflow, job, step).get("APM_REQUIRE_CODEX") for step in steps):
                requiring.append((path.name, job_id))
    assert requiring == [("lifecycle-journeys.yml", "lifecycle-full")], requiring
    workflow = load_workflow(REPO_ROOT / ".github" / "workflows" / "lifecycle-journeys.yml")
    job = workflow_job(workflow, "lifecycle-full")
    names = [step.get("name") for step in job["steps"]]
    install = workflow_step(job, "Install the pinned Codex CLI")
    assert install["run"].split() == [
        "npm",
        "install",
        "-g",
        f"@openai/codex@{MINIMUM_CODEX_VERSION}",
    ]
    run = workflow_step(job, "Run the full lifecycle suite")
    assert effective_env(workflow, job, run)["APM_REQUIRE_CODEX"] == "1"
    assert "tests/lifecycle" in run["run"].split()
    assert names.index("Install the pinned Codex CLI") < names.index("Run the full lifecycle suite")


def test_every_quality_module_runs_in_some_workflow_job() -> None:
    """A tests/quality module that no job collects is a contract CI never checks."""
    workflows = REPO_ROOT / ".github" / "workflows"
    targets: set[str] = set()
    for path in sorted(workflows.glob("*.yml")):
        if path.name.endswith(".lock.yml"):
            continue
        for job in (load_workflow(path).get("jobs") or {}).values():
            if isinstance(job, dict):
                targets.update(target.rstrip("/") for target in _pytest_targets(job))
    from apm_cli.utils.paths import portable_relpath

    modules = sorted(
        portable_relpath(path, REPO_ROOT)
        for path in (REPO_ROOT / "tests" / "quality").glob("test_*.py")
    )
    orphans = [
        module
        for module in modules
        if not any(module == target or module.startswith(f"{target}/") for target in targets)
    ]
    assert orphans == [], f"no workflow job runs these modules: {orphans}"


CACHE_FULL_MATRIX_NODE = (
    "tests/integration/test_architecture_linter_session_cache.py::"
    "test_session_cache_findings_match_uncached_runs_full_matrix"
)


def test_cache_full_matrix_replay_runs_in_the_nightly_and_rc_lane() -> None:
    """The env-gated full-matrix cache replay has a schedule, not only "on demand".

    PR shards keep the per-group sample; the nightly lifecycle workflow (also
    dispatched on each release-candidate ref) replays the full matrix with
    PYTEST_PERF=1 across round-robin shards, and its tracking-issue signal
    waits for that job.
    """
    workflow = load_workflow(REPO_ROOT / ".github" / "workflows" / "lifecycle-journeys.yml")
    assert "schedule" in workflow["on"]
    assert "ref" in workflow["on"]["workflow_dispatch"]["inputs"]
    job = workflow_job(workflow, "architecture-cache-full-matrix")
    assert job["steps"][0]["with"]["ref"] == JOURNEYS_RESOLVED_REF
    assert all(key not in job for key in ("if", "continue-on-error"))
    step = workflow_step(job, "Replay the full owner mutation matrix through the session cache")
    assert "if" not in step and "continue-on-error" not in step
    env = effective_env(workflow, job, step)
    assert env["PYTEST_PERF"] == "1"
    # The replay fans out (#5475); the shard spec comes from the strategy
    # contexts so the shards always cover every case, and one slow shard
    # never cancels the others.
    assert env["APM_ARCH_CACHE_SHARD"] == "${{ strategy.job-index }}/${{ strategy.job-total }}"
    assert job["strategy"]["fail-fast"] is False
    assert len(job["strategy"]["matrix"]["shard"]) > 1
    # Each shard reports its wall time against its own cap in the job summary.
    assert "GITHUB_STEP_SUMMARY" in step["run"]
    assert f"cap {job['timeout-minutes']}m" in step["run"]
    # A dispatched pre-sharding ref replays once (shard 0), not once per shard.
    assert "grep -q APM_ARCH_CACHE_SHARD" in step["run"]
    tokens = step["run"].replace("\\\n", " ").split()
    assert CACHE_FULL_MATRIX_NODE in tokens
    assert ("-m", "benchmark") in set(pairwise(tokens))
    signal = workflow_job(workflow, "signal")
    assert "architecture-cache-full-matrix" in signal["needs"]
    result = workflow_step(signal, "Open, update or close the tracking issue")["env"]["RESULT"]
    assert "needs.architecture-cache-full-matrix.result" in result


def _assert_no_shared_cache(steps_by_owner: dict[str, list[WorkflowNode]]) -> None:
    """No step restores or saves a shared cache (#4531)."""
    for owner, steps in steps_by_owner.items():
        for step in steps:
            uses = str(step.get("uses", ""))
            assert not uses.startswith("actions/cache"), (owner, step.get("name"))
            with_block = step.get("with") or {}
            if uses.startswith("astral-sh/setup-uv"):
                assert with_block.get("enable-cache") is False, (owner, step.get("name"))
            if uses.startswith(("actions/setup-python", "actions/setup-node")):
                assert "cache" not in with_block, (owner, step.get("name"))


def test_dispatched_ref_lifecycle_workflow_uses_no_shared_cache() -> None:
    """A workflow that checks out an arbitrary dispatched ref never touches a shared cache.

    Code from that ref must not save a cache a default-branch run later restores.
    """
    workflow = load_workflow(REPO_ROOT / ".github" / "workflows" / "lifecycle-journeys.yml")
    assert "ref" in workflow["on"]["workflow_dispatch"]["inputs"]
    _assert_no_shared_cache(
        {job_id: job.get("steps") or [] for job_id, job in workflow["jobs"].items()}
    )


JOURNEYS_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "lifecycle-journeys.yml"
JOURNEYS_RESOLVE_JOB = "resolve-ref"
JOURNEYS_RESOLVE_STEP = "Resolve the requested ref to a tracked commit"
JOURNEYS_RESOLVED_REF = "${{ needs.resolve-ref.outputs.sha }}"
JOURNEYS_CHECKOUT_JOBS = ("journeys", "lifecycle-full", "architecture-cache-full-matrix")
_DISPATCH_REF = re.compile(r"inputs\s*\.\s*ref\b|inputs\[\s*['\"]ref['\"]\s*\]")


def _job_needs(job: WorkflowNode) -> list[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def _assert_journeys_ref_gate(workflow: WorkflowNode) -> None:
    """Every checkout tests the commit resolve-ref vetted; nothing else reads the input."""
    assert workflow.get("permissions") == {"contents": "read"}, workflow.get("permissions")
    resolve = workflow_job(workflow, JOURNEYS_RESOLVE_JOB)
    assert resolve.get("permissions") == {"contents": "read"}, resolve.get("permissions")
    assert not _job_needs(resolve), resolve.get("needs")
    assert resolve.get("outputs", {}).get("sha") == "${{ steps.resolve.outputs.sha }}"
    resolve_step = workflow_step(resolve, JOURNEYS_RESOLVE_STEP)
    assert resolve_step.get("id") == "resolve"
    assert (resolve_step.get("env") or {}).get("REQUESTED_REF") == "${{ inputs.ref }}"
    checkout_jobs: list[str] = []
    for job_id, job in workflow["jobs"].items():
        if job_id == "signal":
            assert job.get("permissions") == {"issues": "write"}, job.get("permissions")
            assert "github.event_name == 'schedule'" in str(job.get("if", ""))
        else:
            assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}, job_id
        for step in job.get("steps") or []:
            scrubbed = deepcopy(step)
            if step is resolve_step:
                scrubbed["env"].pop("REQUESTED_REF")
            assert not _DISPATCH_REF.search(json.dumps(scrubbed)), (job_id, step.get("name"))
            if not str(step.get("uses", "")).startswith("actions/checkout@"):
                continue
            with_block = step.get("with") or {}
            assert with_block.get("persist-credentials") is False, (job_id, step.get("name"))
            if job_id == JOURNEYS_RESOLVE_JOB:
                assert "ref" not in with_block, with_block
                continue
            checkout_jobs.append(job_id)
            assert JOURNEYS_RESOLVE_JOB in _job_needs(job), (job_id, job.get("needs"))
            assert with_block.get("ref") == JOURNEYS_RESOLVED_REF, (job_id, with_block)
    assert checkout_jobs, "no job checks out the resolved commit"


def test_lifecycle_journeys_checks_out_only_the_resolved_commit() -> None:
    _assert_journeys_ref_gate(load_workflow(JOURNEYS_WORKFLOW))


@pytest.mark.parametrize("job_id", JOURNEYS_CHECKOUT_JOBS)
@pytest.mark.parametrize("mutation", ["checkout-input", "drop-needs", "run-input"])
def test_lifecycle_journeys_ref_gate_drift_fails(job_id: str, mutation: str) -> None:
    workflow = load_workflow(JOURNEYS_WORKFLOW)
    job = workflow_job(workflow, job_id)
    if mutation == "checkout-input":
        job["steps"][0]["with"]["ref"] = "${{ inputs.ref }}"
    elif mutation == "drop-needs":
        job.pop("needs")
    else:
        last_run = next(step for step in reversed(job["steps"]) if "run" in step)
        last_run["run"] += "\ngit checkout ${{ github.event.inputs.ref }}\n"
    with pytest.raises(AssertionError):
        _assert_journeys_ref_gate(workflow)


@pytest.mark.parametrize("mutation", ["write-permission", "persisted-credentials", "env-alias"])
def test_lifecycle_journeys_resolve_job_drift_fails(mutation: str) -> None:
    workflow = load_workflow(JOURNEYS_WORKFLOW)
    resolve = workflow_job(workflow, JOURNEYS_RESOLVE_JOB)
    if mutation == "write-permission":
        resolve["permissions"] = {"contents": "write"}
    elif mutation == "persisted-credentials":
        resolve["steps"][0]["with"]["persist-credentials"] = True
    else:
        workflow_step(resolve, JOURNEYS_RESOLVE_STEP)["env"]["SECOND"] = "${{ inputs.ref }}"
    with pytest.raises(AssertionError):
        _assert_journeys_ref_gate(workflow)


def _git(cwd: Path, *args: str) -> str:
    command = ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args]
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture(scope="module")
def journeys_clone(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    """A clone whose origin has main, release/1.0 (tagged v1.0.0) and an untracked side branch."""
    origin = tmp_path_factory.mktemp("journeys-origin")
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "main")
    commits = {"main": _git(origin, "rev-parse", "HEAD")}
    for branch in ("release/1.0", "side"):
        _git(origin, "checkout", "-q", "-b", branch, commits["main"])
        _git(origin, "commit", "-q", "--allow-empty", "-m", branch)
        commits[branch] = _git(origin, "rev-parse", "HEAD")
    _git(origin, "tag", "v1.0.0", commits["release/1.0"])
    _git(origin, "checkout", "-q", "main")
    clone = tmp_path_factory.mktemp("journeys-clone") / "repo"
    _git(origin.parent, "clone", "-q", str(origin), str(clone))
    return clone, commits


def _resolve_dispatch(clone: Path, requested: str, tmp_path: Path) -> tuple[int, str, str]:
    step = workflow_step(
        workflow_job(load_workflow(JOURNEYS_WORKFLOW), JOURNEYS_RESOLVE_JOB),
        JOURNEYS_RESOLVE_STEP,
    )
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    result = run_bash(
        f"cd {shlex.quote(clone.as_posix())}\n{step['run']}",
        env={"REQUESTED_REF": requested, "DEFAULT_SHA": "d" * 40, "GITHUB_OUTPUT": str(output)},
    )
    resolved = dict(
        line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if line
    )
    return result.returncode, resolved.get("sha", ""), result.stdout + result.stderr


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("", "default"),
        ("main", "main"),
        ("release/1.0", "release/1.0"),
        ("v1.0.0", "release/1.0"),
        ("<main-sha>", "main"),
        ("<release/1.0-sha>", "release/1.0"),
    ],
)
def test_lifecycle_journeys_resolve_admits_tracked_commits(
    journeys_clone: tuple[Path, dict[str, str]], tmp_path: Path, requested: str, expected: str
) -> None:
    clone, commits = journeys_clone
    if requested.startswith("<"):
        requested = commits[requested[1:].removesuffix("-sha>")]
    code, sha, output = _resolve_dispatch(clone, requested, tmp_path)
    assert code == 0, output
    assert sha == ("d" * 40 if expected == "default" else commits[expected]), output


@pytest.mark.parametrize(
    ("requested", "message"),
    [
        ("side", "is not on main or a release/* branch"),
        ("<side-sha>", "is not on main or a release/* branch"),
        ("0" * 40, "does not resolve to a commit"),
        ("--output=x", "is not a commit SHA, branch or tag name"),
        ("main;id", "is not a commit SHA, branch or tag name"),
    ],
)
def test_lifecycle_journeys_resolve_refuses_untracked_refs(
    journeys_clone: tuple[Path, dict[str, str]], tmp_path: Path, requested: str, message: str
) -> None:
    clone, commits = journeys_clone
    if requested.startswith("<"):
        requested = commits[requested[1:].removesuffix("-sha>")]
    code, sha, output = _resolve_dispatch(clone, requested, tmp_path)
    assert code == 1, output
    assert sha == "", output
    assert message in output and "Allowed: a commit on main or a release/* branch" in output


# Merge train (#4574): merge-train.yml proves one exact speculative SHA on a
# queue/* ref and reports a single `train-gate` check. Full scope runs Tier 1
# and Tier 2 as reusable workflows; the guard runs the lint chain (one owner,
# shared with ci.yml's Lint job) and every tests/quality module.
MERGE_TRAIN_WORKFLOW = "merge-train.yml"
TRAIN_BRANCHES = ["queue/t*/p*", "queue/b*/p*"]
TRAIN_SCOPE_JOB = "scope"
TRAIN_GUARD_JOB = "guard"
TRAIN_GATE_JOB = "train-gate"
TRAIN_GATE_STEP = "Require every train job"
TRAIN_SCOPE_STEP = "Parse scope"
TRAIN_RATCHET_STEP = "Run ratchet contract tests"
TRAIN_TIERS = {
    "tier1": "ci.yml",
    "tier2": "ci-integration.yml",
    "spec": "spec-conformance.yml",
    "owner": "owner-surface.yml",
}
# A branch deletion fires `push` with deleted true on the default branch SHA.
TRAIN_NOT_DELETED = "github.event.deleted != true"
TRAIN_FULL_SCOPE = f"{TRAIN_NOT_DELETED} && needs.scope.outputs.scope == 'full'"
TRAIN_CLEANUP_JOB = "cleanup"
TRAIN_CLEANUP_STEP = "Delete the train branch"
TRAIN_BASE_STEP = "Resolve train base"
TRAIN_BASE = "${{ needs.scope.outputs.base_sha }}"
TRAIN_GATE_RESULTS = (
    "SCOPE_RESULT",
    "GUARD_RESULT",
    "TIER1_RESULT",
    "TIER2_RESULT",
    "SPEC_RESULT",
    "OWNER_RESULT",
)
LINT_CHAIN_ACTION = "./.github/actions/lint-chain"
LINT_CHAIN_BASE = (
    "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha "
    "|| inputs.base_sha }}"
)
_PERMISSION_LEVELS = {"none": 0, "read": 1, "write": 2}


def _train_workflows() -> dict[str, WorkflowNode]:
    return {name: deepcopy(workflow) for name, workflow in _load_workflows().items()}


def _lint_chain_steps(root: Path = REPO_ROOT) -> list[WorkflowNode]:
    return load_action_steps(root / LINT_CHAIN_ACTION / "action.yml")


def _assert_train_guard_ratchets(train: WorkflowNode, ci: WorkflowNode, root: Path) -> None:
    """The guard re-runs ci.yml's exact contract selection, never provisional,
    and every other tests/quality module exactly once."""
    from apm_cli.utils.paths import portable_relpath

    guard = workflow_job(train, TRAIN_GUARD_JOB)
    assert workflow_step(guard, TRAIN_RATCHET_STEP)["run"] == _ratchet_step(ci)["run"]
    for step in _run_steps(guard):
        assert all(key not in step for key in ("if", "continue-on-error")), step.get("name")
    assert ALLOW_PROVISIONAL_KEY not in str(guard)
    targets = Counter(_pytest_targets(guard))
    quality = {
        portable_relpath(path, root) for path in (root / "tests" / "quality").glob("test_*.py")
    }
    assert {target for target in targets if target.startswith(f"{REPOSITORY_ROOT}/")} == quality
    assert all(targets[module] == 1 for module in quality), targets


def _assert_merge_train_triggers(train: WorkflowNode) -> None:
    """Only write-access queue/* pushes and manual dispatch start a train."""
    triggers = train["on"]
    assert isinstance(triggers, dict)
    assert set(triggers) == {"push", "workflow_dispatch"}, sorted(triggers)
    assert triggers["push"] == {"branches": TRAIN_BRANCHES}
    # A probe dispatches the queue branch itself; no input may name another commit.
    assert not triggers["workflow_dispatch"], triggers["workflow_dispatch"]
    assert train["permissions"] == {"contents": "read"}
    # One group per run: a shared group still replaces a pending run.
    assert train["concurrency"] == {
        "group": "merge-train-${{ github.ref }}-${{ github.run_id }}",
        "cancel-in-progress": False,
    }
    for job_id, job in train["jobs"].items():
        assert TRAIN_NOT_DELETED in str(job.get("if", "")).split(" && "), (
            f"{job_id} must skip the push a branch deletion fires"
        )


def _assert_train_checkouts_default_ref(train: WorkflowNode) -> None:
    """Every train job tests the triggering commit, never a requested one (CodeQL
    cache poisoning)."""
    checkouts = [
        (job_id, step)
        for job_id, job in train["jobs"].items()
        for step in _run_steps(job)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts
    for job_id, step in checkouts:
        with_block = step.get("with") or {}
        assert "ref" not in with_block and "repository" not in with_block, job_id


def _permission_union(workflow: WorkflowNode) -> dict[str, str]:
    """The widest GITHUB_TOKEN scope any job of a called workflow requests."""
    union: dict[str, str] = {}
    nodes = [workflow, *workflow["jobs"].values()]
    for node in nodes:
        permissions = node.get("permissions")
        if not isinstance(permissions, dict):
            continue
        for scope, level in permissions.items():
            if _PERMISSION_LEVELS[level] > _PERMISSION_LEVELS.get(union.get(scope, "none"), 0):
                union[scope] = level
    return union


def _train_guard_commands(train: WorkflowNode) -> list[list[str]]:
    guard = expand_local_actions(workflow_job(train, TRAIN_GUARD_JOB), REPO_ROOT)
    return [
        command for step in _run_steps(guard) if "run" in step for command in shell_commands(step)
    ]


def _merge_group_commands(job: WorkflowNode) -> list[list[str]]:
    """The commands a job runs on merge_group (steps gated to pull_request are skipped)."""
    return [
        command
        for step in _run_steps(job)
        if "run" in step
        and not str(step.get("if", "")).startswith("github.event_name == 'pull_request'")
        for command in shell_commands(step)
    ]


def _assert_merge_train_full_scope(workflows: dict[str, WorkflowNode]) -> None:
    """A full train runs every merge_group check: Tier 1 and Tier 2 whole, and the
    guard replays any merge_group check produced outside them."""
    train = workflows[MERGE_TRAIN_WORKFLOW]
    called: dict[str, str] = {}
    for job_id, job in train["jobs"].items():
        uses = job.get("uses")
        if uses is None:
            continue
        assert str(uses).startswith("./.github/workflows/"), (job_id, uses)
        called[str(uses).removeprefix("./.github/workflows/")] = job_id
        assert job["needs"] == [TRAIN_SCOPE_JOB], job_id
        assert job["if"] == TRAIN_FULL_SCOPE, job_id
        assert job["with"] == {"base_sha": TRAIN_BASE}, job_id
    for name, job_id in called.items():
        callee = workflows[name]
        tier = train["jobs"][job_id]
        call = callee["on"].get("workflow_call")
        assert isinstance(call, dict), f"{name} must be callable"
        assert call["inputs"]["base_sha"]["required"] is False
        for callee_job_id, callee_job in callee["jobs"].items():
            # These conditions are all true on a push, so the job runs on the train.
            assert _runs_on_merge_group(callee_job), f"{name}:{callee_job_id} skips on a train"
        assert tier["permissions"] == _permission_union(callee), job_id
        uses_secrets = "secrets." in json.dumps(callee["jobs"])
        assert (tier.get("secrets") == "inherit") is uses_secrets, job_id
    guard_commands = _train_guard_commands(train)
    merge_time = _expected_checks(workflows["merge-gate.yml"])[MERGE_GROUP_EVENT]
    producers = _merge_group_producers(workflows)
    uncovered = []
    for check in merge_time:
        for producer in producers.get(check, ["<none>:<none>"]):
            workflow_name, _, job_id = producer.partition(":")
            if workflow_name in called:
                continue
            job = workflows.get(workflow_name, {}).get("jobs", {}).get(job_id)
            commands = _merge_group_commands(job) if isinstance(job, dict) else []
            if not commands or any(command not in guard_commands for command in commands):
                uncovered.append(check)
    assert not uncovered, f"a full train does not run these merge_group checks: {uncovered}"
    assert {job_id: name for name, job_id in called.items()} == TRAIN_TIERS


def _assert_train_gate(train: WorkflowNode) -> None:
    """train-gate always runs, needs every other job and reads every result."""
    gate = workflow_job(train, TRAIN_GATE_JOB)
    assert gate["name"] == TRAIN_GATE_JOB
    assert gate["if"] == f"always() && {TRAIN_NOT_DELETED}"
    assert "continue-on-error" not in gate
    # The verdict never depends on cleanup, which runs after it.
    others = [
        job_id for job_id in train["jobs"] if job_id not in (TRAIN_GATE_JOB, TRAIN_CLEANUP_JOB)
    ]
    assert sorted(gate["needs"]) == sorted(others), gate["needs"]
    step = workflow_step(gate, TRAIN_GATE_STEP)
    assert all(key not in step for key in ("if", "continue-on-error"))
    for job_id, name in zip(others, TRAIN_GATE_RESULTS, strict=True):
        assert step["env"].get(name) == f"${{{{ needs.{job_id}.result }}}}", name


def _run_train_gate(step: WorkflowNode, tmp_path: Path, env: dict[str, str]) -> int:
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        env={"PATH": os.environ["PATH"], "GITHUB_STEP_SUMMARY": str(tmp_path / "s.md"), **env},
    )
    return result.returncode


def _assert_h4_step(step: WorkflowNode) -> None:
    """Rule H4 runs on every pull request over the body (env only) and the PR's commits,
    read from git over fresh base tip..head (#5682), never the capped API."""
    assert step["name"] == "Known cells cite no issue this PR closes"
    assert step["if"] == "github.event_name == 'pull_request'"
    assert "continue-on-error" not in step
    assert step["env"] == {
        "PR_BODY": "${{ github.event.pull_request.body }}",
        "PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
        "PR_BASE_REF": "${{ github.event.pull_request.base.ref }}",
        "PR_COMMIT_COUNT": "${{ github.event.pull_request.commits }}",
    }
    assert "${{" not in step["run"], "the PR body and refs must never be inlined in run"
    commands = shell_commands(step)
    assert commands[0] == ["printf", "%s", "$PR_BODY", ">", "$RUNNER_TEMP/pr-body.md"]
    # Fail closed: a base fetch error stops the step instead of checking the body alone.
    fetch = [
        "git",
        "fetch",
        "--no-tags",
        "origin",
        "+refs/heads/$PR_BASE_REF:refs/h4/base-tip",
    ]
    assert commands[1][: len(fetch) + 1] == [*fetch, "||"]
    assert commands[1][-2:] == ["1;", "}"]
    assert commands[2] == [
        "uv",
        "run",
        "--frozen",
        "--extra",
        "dev",
        "python",
        "-m",
        "tests.quality.known_cell_closing",
        "$RUNNER_TEMP/pr-body.md",
        "--head-sha",
        "$PR_HEAD_SHA",
        "--base-tip",
        "refs/h4/base-tip",
        "--commit-count",
        "$PR_COMMIT_COUNT",
    ]
    assert len(commands) == 3


_LIVE_KNOWN_CELLS = (
    "uv run --frozen --extra dev python -m tests.quality.known_cell_issues --check-live"
)
_LIVE_STEP = "Known cells cite open issues (live GitHub state)"
KNOWN_CELLS_LIVE_WORKFLOW = "known-cells-live.yml"


def _assert_live_known_cells_step(step: WorkflowNode) -> None:
    """The live known-cell check (#5072): one exact command, the job token, fail-closed."""
    assert step["name"] == _LIVE_STEP, step.get("name")
    assert all(key not in step for key in ("if", "continue-on-error")), step
    assert step["run"].strip() == _LIVE_KNOWN_CELLS, step["run"]
    assert step.get("env") == {"GH_TOKEN": "${{ github.token }}"}, step.get("env")


def _live_steps(workflow: WorkflowNode) -> list[tuple[str, WorkflowNode]]:
    return [
        (job_id, step)
        for job_id, job in workflow["jobs"].items()
        for step in _run_steps(job)
        if "--check-live" in str(step.get("run", ""))
    ]


def _assert_known_cells_live_placement(workflows: Mapping[str, WorkflowNode], chain) -> None:
    """PR Lint and the main push gate read no live issue state; a train fails closed
    on it; main pushes and a daily run read it as a ledger-state signal (#5072)."""
    assert not any("--check-live" in str(step.get("run", "")) for step in chain)
    # The main push gate never sees it, so a closed issue is never a code red on main.
    for name in ("ci.yml", MAIN_PUSH_GATE_WORKFLOW):
        assert not _live_steps(workflows[name]), name
    train = workflows[MERGE_TRAIN_WORKFLOW]
    live = _live_steps(train)
    assert [job_id for job_id, _ in live] == [TRAIN_GUARD_JOB], live
    guard_steps = _run_steps(workflow_job(train, TRAIN_GUARD_JOB))
    chain_at = next(
        i for i, step in enumerate(guard_steps) if step.get("uses") == LINT_CHAIN_ACTION
    )
    assert guard_steps[chain_at + 1] is live[0][1], "the live step follows the lint chain"
    _assert_live_known_cells_step(live[0][1])
    ledger = workflows[KNOWN_CELLS_LIVE_WORKFLOW]
    assert "ledger state" in ledger["name"], ledger["name"]
    triggers = ledger["on"]
    assert set(triggers) == {"push", "schedule", "workflow_dispatch"}, sorted(triggers)
    assert triggers["push"] == {"branches": ["main"]}, triggers["push"]
    assert not triggers["workflow_dispatch"], triggers["workflow_dispatch"]
    assert ledger.get("permissions") == {"contents": "read"}, ledger.get("permissions")
    check = workflow_job(ledger, "check")
    assert check["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read"}
    assert all(key not in check for key in ("if", "continue-on-error")), check
    assert check["outputs"] == {"cells": "${{ steps.live.outputs.cells }}"}, check.get("outputs")
    live_step = workflow_step(check, _LIVE_STEP)
    assert live_step.get("id") == "live" and "continue-on-error" not in live_step, live_step
    assert live_step.get("env") == {"GH_TOKEN": "${{ github.token }}"}, live_step.get("env")
    lines = [line.strip() for line in live_step["run"].strip().splitlines()]
    assert any(line.startswith(_LIVE_KNOWN_CELLS + " ") for line in lines), lines
    assert lines[-1] == 'exit "$status"', "the step keeps the check's exit status"
    assert 'delimiter="cells_$(openssl rand -hex 16)"' in lines, "an unguessable output delimiter"
    signal = workflow_job(ledger, "signal")
    assert signal["needs"] == ["check"], signal.get("needs")
    assert signal["permissions"] == {"issues": "write"}, signal.get("permissions")
    assert signal["if"] == "always() && github.event_name != 'workflow_dispatch'", signal.get("if")
    # Serialized across runs: two failures never open two issues.
    assert signal.get("concurrency") == {
        "group": "known-cells-live-signal",
        "cancel-in-progress": False,
    }
    step = workflow_step(signal, "Open, update or close the tracking issue")
    assert step["env"] == {
        "RESULT": "${{ needs.check.result }}",
        "CELLS": "${{ needs.check.outputs.cells }}",
    }, step["env"]
    script = step["with"]["script"]
    assert "ledger-state red" in script, "the issue names the classification"
    assert "### Affected cells" in script and "recorded > context.runId" in script, script
    assert "['````', cells, '````']" in script, "a four-backtick fence: a cell line cannot close it"


def _known_cells_workflows() -> dict[str, WorkflowNode]:
    workflows = REPO_ROOT / ".github" / "workflows"
    names = ("ci.yml", MAIN_PUSH_GATE_WORKFLOW, MERGE_TRAIN_WORKFLOW, KNOWN_CELLS_LIVE_WORKFLOW)
    return {name: load_workflow(workflows / name) for name in names}


def test_live_known_cell_check_never_runs_on_pull_requests() -> None:
    _assert_known_cells_live_placement(_known_cells_workflows(), _lint_chain_steps())


@pytest.mark.parametrize(
    "mutation",
    [
        "in-chain",
        "in-main-gate",
        "soft-train",
        "drop-train",
        "no-main-push",
        "unserialized-signal",
        "masked-exit",
        "no-signal",
    ],
)
def test_live_known_cell_placement_drift_fails(mutation: str) -> None:
    workflows = _known_cells_workflows()
    chain = deepcopy(_lint_chain_steps())
    train_live = _live_steps(workflows[MERGE_TRAIN_WORKFLOW])[0][1]
    if mutation == "in-chain":
        chain.append(deepcopy(train_live))
    elif mutation == "in-main-gate":
        gate = workflows[MAIN_PUSH_GATE_WORKFLOW]["jobs"]["main-push-gate"]
        gate["steps"].append(deepcopy(train_live))
    elif mutation == "soft-train":
        train_live["continue-on-error"] = True
    elif mutation == "drop-train":
        steps = workflows[MERGE_TRAIN_WORKFLOW]["jobs"][TRAIN_GUARD_JOB]["steps"]
        steps.remove(train_live)
    elif mutation == "no-main-push":
        workflows[KNOWN_CELLS_LIVE_WORKFLOW]["on"].pop("push")
    elif mutation == "unserialized-signal":
        workflows[KNOWN_CELLS_LIVE_WORKFLOW]["jobs"]["signal"].pop("concurrency")
    elif mutation == "masked-exit":
        step = workflows[KNOWN_CELLS_LIVE_WORKFLOW]["jobs"]["check"]["steps"][-1]
        step["run"] = step["run"].replace('exit "$status"', "exit 0")
    else:
        workflows[KNOWN_CELLS_LIVE_WORKFLOW]["jobs"]["signal"]["if"] = "always()"
    with pytest.raises((AssertionError, StopIteration)):
        _assert_known_cells_live_placement(workflows, chain)


def _assert_lint_chain_single_owner(ci: WorkflowNode, train: WorkflowNode) -> None:
    """ci.yml's Lint job and the train guard run the one lint-chain action."""
    lint = workflow_job(ci, "lint")
    assert lint["name"] == "Lint"
    # PR Lint reads no live issue state (#5072); the train guard does (GraphQL).
    assert lint["permissions"] == {"contents": "read", "pull-requests": "read"}
    lint_steps = _run_steps(lint)
    assert [str(step.get("uses", "")).partition("@")[0] for step in lint_steps] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "",
        LINT_CHAIN_ACTION,
    ]
    assert lint_steps[3]["with"] == {"base-sha": LINT_CHAIN_BASE}
    # H4 reads the PR's commits from git: the whole history must be present, and H4
    # runs before the lint chain's --depth=1 base fetch marks the clone shallow (#5682).
    assert lint_steps[0].get("with") == {"fetch-depth": 0}
    _assert_h4_step(lint_steps[2])
    guard = workflow_job(train, TRAIN_GUARD_JOB)
    assert guard["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read"}
    chain = [step for step in _run_steps(guard) if step.get("uses") == LINT_CHAIN_ACTION]
    assert len(chain) == 1 and chain[0]["with"] == {"base-sha": TRAIN_BASE}
    action_steps = _lint_chain_steps()
    assert action_steps and all(step.get("shell") == "bash" for step in action_steps)
    # Each action step's first command identifies it; a job may not run one itself.
    owned = [shell_commands(step)[0] for step in action_steps]
    for job in (lint, guard):
        inlined = [
            command
            for step in _run_steps(job)
            if "run" in step
            for command in shell_commands(step)
            if command in owned
        ]
        assert not inlined, f"lint-chain commands inlined outside the action: {inlined}"


def test_merge_train_triggers_only_on_queue_refs() -> None:
    _assert_merge_train_triggers(_train_workflows()[MERGE_TRAIN_WORKFLOW])


@pytest.mark.parametrize(
    "mutation",
    [
        "pull-request-target",
        "push-main",
        "drop-pattern",
        "dispatch-input",
        "shared-group",
        "scope-runs-on-deletion",
    ],
)
def test_merge_train_trigger_drift_fails(mutation: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    if mutation == "shared-group":
        train["concurrency"]["group"] = "merge-train-${{ github.ref }}"
    elif mutation == "scope-runs-on-deletion":
        del train["jobs"][TRAIN_SCOPE_JOB]["if"]
    elif mutation == "dispatch-input":
        train["on"]["workflow_dispatch"] = {"inputs": {"ref": {"type": "string"}}}
    elif mutation == "pull-request-target":
        train["on"]["pull_request_target"] = {"branches": ["main"]}
    elif mutation == "push-main":
        train["on"]["push"]["branches"].append("main")
    else:
        train["on"]["push"]["branches"].pop()
    with pytest.raises(AssertionError):
        _assert_merge_train_triggers(train)


def test_merge_train_full_scope_covers_the_merge_group_gate() -> None:
    _assert_merge_train_full_scope(_train_workflows())


@pytest.mark.parametrize(
    "mutation", ["drop-tier2", "drop-secrets", "narrow-permissions", "gated-callee", "drop-notice"]
)
def test_merge_train_full_scope_drift_fails(mutation: str) -> None:
    workflows = _train_workflows()
    train = workflows[MERGE_TRAIN_WORKFLOW]
    if mutation == "drop-tier2":
        del train["jobs"]["tier2"]
    elif mutation == "drop-secrets":
        del train["jobs"]["tier2"]["secrets"]
    elif mutation == "narrow-permissions":
        train["jobs"]["tier2"]["permissions"] = {"contents": "read"}
    elif mutation == "gated-callee":
        workflows["ci.yml"]["jobs"]["lint"]["if"] = "github.event_name == 'merge_group'"
    else:
        steps = train["jobs"][TRAIN_GUARD_JOB]["steps"]
        steps[:] = [step for step in steps if step.get("name") != "Verify NOTICE is up to date"]
    with pytest.raises(AssertionError):
        _assert_merge_train_full_scope(workflows)


def test_train_gate_needs_every_job_and_always_runs() -> None:
    _assert_train_gate(_train_workflows()[MERGE_TRAIN_WORKFLOW])


@pytest.mark.parametrize(
    "mutation", ["drop-need", "drop-always", "ignore-result", "need-cleanup", "drop-deleted-guard"]
)
def test_train_gate_drift_fails(mutation: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    gate = train["jobs"][TRAIN_GATE_JOB]
    if mutation == "drop-need":
        gate["needs"].remove("tier2")
    elif mutation == "drop-always":
        gate["if"] = TRAIN_NOT_DELETED
    elif mutation == "need-cleanup":
        gate["needs"].append(TRAIN_CLEANUP_JOB)
    elif mutation == "drop-deleted-guard":
        gate["if"] = "always()"
    else:
        del workflow_step(gate, TRAIN_GATE_STEP)["env"]["GUARD_RESULT"]
    with pytest.raises(AssertionError):
        _assert_train_gate(train)


@pytest.mark.parametrize(
    ("scope", "baseline"),
    [
        ("full", ("success", "success", "success", "success", "success", "success")),
        ("guard", ("success", "success", "skipped", "skipped", "skipped", "skipped")),
    ],
)
def test_train_gate_passes_only_when_every_job_is_green(
    tmp_path: Path, scope: str, baseline: tuple[str, ...]
) -> None:
    step = workflow_step(
        workflow_job(_train_workflows()[MERGE_TRAIN_WORKFLOW], TRAIN_GATE_JOB), TRAIN_GATE_STEP
    )
    cases = [baseline]
    for index in range(len(baseline)):
        for outcome in RESULT_OUTCOMES:
            values = list(baseline)
            values[index] = outcome
            cases.append(tuple(values))
    for values in cases:
        env = {
            name: value
            for name, value in zip(TRAIN_GATE_RESULTS, values, strict=True)
            if value is not None
        }
        code = _run_train_gate(step, tmp_path, {"SCOPE": scope, **env})
        assert (code == 0) == (values == baseline), (scope, values)
    assert (
        _run_train_gate(step, tmp_path, dict(zip(TRAIN_GATE_RESULTS, baseline, strict=True))) != 0
    )
    assert "| ref | sha | scope | base |" in (tmp_path / "s.md").read_text(encoding="utf-8")


def test_train_gate_excuses_failed_jobs_only_when_every_failure_is_inherited(
    tmp_path: Path,
) -> None:
    """INHERITED_ONLY (the baseline step's output, #4704) turns a failed full-scope job
    green; it never excuses a scope failure, a cancelled or skipped job, or guard scope."""
    gate = workflow_job(_train_workflows()[MERGE_TRAIN_WORKFLOW], TRAIN_GATE_JOB)
    step = workflow_step(gate, TRAIN_GATE_STEP)
    assert step["env"]["INHERITED_ONLY"] == "${{ steps.baseline.outputs.inherited_only }}"
    green = ("success",) * len(TRAIN_GATE_RESULTS)
    for index in range(1, len(TRAIN_GATE_RESULTS)):
        for outcome, excused in (("failure", True), ("cancelled", False), ("skipped", False)):
            env = dict(zip(TRAIN_GATE_RESULTS, green, strict=True))
            env[TRAIN_GATE_RESULTS[index]] = outcome
            for inherited in ("true", "false"):
                code = _run_train_gate(
                    step, tmp_path, {"SCOPE": "full", "INHERITED_ONLY": inherited, **env}
                )
                assert (code == 0) == (excused and inherited == "true"), (index, outcome)
    scope_failed = dict(zip(TRAIN_GATE_RESULTS, green, strict=True)) | {"SCOPE_RESULT": "failure"}
    assert _run_train_gate(
        step, tmp_path, {"SCOPE": "full", "INHERITED_ONLY": "true", **scope_failed}
    )
    guard_only = dict(
        zip(TRAIN_GATE_RESULTS, ("success", "success") + ("failure",) * 4, strict=True)
    )
    assert _run_train_gate(
        step, tmp_path, {"SCOPE": "guard", "INHERITED_ONLY": "true", **guard_only}
    )


def test_train_gate_excusable_steps_match_the_workflows() -> None:
    """gate.py excuses an id-less failure only in a step that re-checks needed jobs'
    results, and attributes a guard failure only to a guard check step. Both lists
    must match the workflows exactly."""
    from scripts.merge_queue import gate, proof

    workflows = _train_workflows()
    aggregation = {}
    for name in TRAIN_TIERS.values():
        for job in workflows[name]["jobs"].values():
            if not (job.get("needs") and "always()" in str(job.get("if", ""))):
                continue
            steps = {
                step["name"]
                for step in job.get("steps", [])
                if "needs." in str(step.get("run", "")) + str(step.get("env", ""))
            }
            if steps:
                aggregation[job["name"]] = steps
    assert aggregation == {name: set(steps) for name, steps in gate.AGGREGATION_STEPS.items()}
    guard_steps = [
        step.get("name")
        for step in workflow_job(workflows[MERGE_TRAIN_WORKFLOW], TRAIN_GUARD_JOB)["steps"]
    ]
    checks = guard_steps[guard_steps.index("Install dependencies") + 1 :]
    assert set(checks) == set(proof.GUARD_CHECKS)


TRAIN_SCOPE_CASES = [
    ("queue/t0001/p1-guard", "guard"),
    ("queue/t0001/p3-full", "full"),
    ("queue/b0123456789ab/p0-full", "full"),
    ("queue/b0123456789ab/p1-full", None),
    ("queue/b0123456789ab/p0-guard", None),
    ("queue/t0001/p1", None),
    ("queue/t0001/p1-fast", None),
    ("queue/tx/p1-full", None),
    ("main", None),
    ("feature/queue/t0001/p1-full", None),
]


@pytest.mark.parametrize(("ref", "expected"), TRAIN_SCOPE_CASES)
def test_train_scope_parses_only_train_refs(tmp_path: Path, ref: str, expected: str | None) -> None:
    """Push or dispatch, only a queue branch name sets a scope."""
    step = workflow_step(
        workflow_job(_train_workflows()[MERGE_TRAIN_WORKFLOW], TRAIN_SCOPE_JOB), TRAIN_SCOPE_STEP
    )
    output = tmp_path / "output"
    result = run_bash(step["run"], env={"REF_NAME": ref, "GITHUB_OUTPUT": str(output)})
    if expected is None:
        assert result.returncode != 0, result.stdout
        assert not output.exists()
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8").splitlines() == [f"scope={expected}"]


@pytest.fixture(scope="module")
def train_repo(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    """main: old -> base (origin/main); the train head is one commit on base."""
    repo = tmp_path_factory.mktemp("train-repo")
    _git(repo, "init", "-q", "-b", "main")
    commits: dict[str, str] = {}
    for name in ("old", "base"):
        (repo / "f.txt").write_text(name, encoding="utf-8")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-q", "-m", name)
        commits[name] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", commits["base"])
    return repo, commits


@pytest.mark.parametrize(
    ("trailer", "accepted"),
    [("", True), ("<base>", True), ("<old>", False), ("not-a-sha", False)],
)
def test_train_base_trailer_must_equal_the_merge_base(
    train_repo: tuple[Path, dict[str, str]], tmp_path: Path, trailer: str, accepted: bool
) -> None:
    """An older ancestor as Queue-Base would weaken the baseline-growth ratchets."""
    repo, commits = train_repo
    if trailer.startswith("<"):
        trailer = commits[trailer.strip("<>")]
    message = f"train\n\nQueue-Base: {trailer}" if trailer else "train"
    _git(repo, "checkout", "-q", "-B", "train", commits["base"])
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    step = workflow_step(
        workflow_job(_train_workflows()[MERGE_TRAIN_WORKFLOW], TRAIN_SCOPE_JOB), TRAIN_BASE_STEP
    )
    output = tmp_path / "output"
    result = run_bash(
        f"cd {shlex.quote(str(repo))}\n{step['run']}", env={"GITHUB_OUTPUT": str(output)}
    )
    if not accepted:
        assert result.returncode != 0, result.stdout
        assert not output.exists()
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8").splitlines() == [f"base_sha={commits['base']}"]


def test_merge_train_checks_out_only_the_triggering_commit() -> None:
    _assert_train_checkouts_default_ref(_train_workflows()[MERGE_TRAIN_WORKFLOW])


@pytest.mark.parametrize("job_id", [TRAIN_SCOPE_JOB, TRAIN_GUARD_JOB])
def test_merge_train_checkout_ref_fails(job_id: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    checkout = next(
        step
        for step in train["jobs"][job_id]["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    )
    checkout.setdefault("with", {})["ref"] = "${{ github.event.inputs.ref }}"
    with pytest.raises(AssertionError):
        _assert_train_checkouts_default_ref(train)


def _assert_train_caches_restore_only(steps_by_owner: dict[str, list[WorkflowNode]]) -> None:
    """Train steps may restore caches (main's included) but never save one."""
    for owner, steps in steps_by_owner.items():
        for step in steps:
            uses = str(step.get("uses", "")).partition("@")[0]
            label = (owner, step.get("name", uses))
            with_block = step.get("with") or {}
            assert uses not in ("actions/cache", "actions/cache/save"), label
            if uses == "astral-sh/setup-uv":
                assert with_block.get("enable-cache") is False or (
                    with_block.get("save-cache") is False
                ), label
            if uses in ("actions/setup-python", "actions/setup-node"):
                assert "cache" not in with_block, label
            if uses == "actions/setup-node":
                assert with_block.get("package-manager-cache") is False, label


def _train_cache_steps(train: WorkflowNode) -> dict[str, list[WorkflowNode]]:
    return {
        **{job_id: job.get("steps") or [] for job_id, job in train["jobs"].items()},
        LINT_CHAIN_ACTION: _lint_chain_steps(),
    }


def test_merge_train_and_lint_chain_never_save_a_cache() -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    install = workflow_step(train["jobs"][TRAIN_GUARD_JOB], "Install uv")
    assert install["with"] == {"enable-cache": True, "save-cache": False}
    _assert_train_caches_restore_only(_train_cache_steps(train))


@pytest.mark.parametrize("mutation", ["save-true", "drop-save", "cache-save", "python-cache"])
def test_merge_train_cache_save_fails(mutation: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    guard = train["jobs"][TRAIN_GUARD_JOB]
    install = workflow_step(guard, "Install uv")
    if mutation == "save-true":
        install["with"]["save-cache"] = True
    elif mutation == "drop-save":
        del install["with"]["save-cache"]
    elif mutation == "cache-save":
        guard["steps"].append(
            {"uses": "actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "with": {}}
        )
    else:
        workflow_step(guard, "Set up Python")["with"]["cache"] = "pip"
    with pytest.raises(AssertionError):
        _assert_train_caches_restore_only(_train_cache_steps(train))


def _assert_train_cleanup(train: WorkflowNode) -> None:
    """cleanup deletes the train branch after the verdict and alone may write."""
    cleanup = workflow_job(train, TRAIN_CLEANUP_JOB)
    assert cleanup["needs"] == [TRAIN_SCOPE_JOB, TRAIN_GATE_JOB]
    conditions = str(cleanup.get("if", "")).split(" && ")
    assert "always()" in conditions and TRAIN_NOT_DELETED in conditions, cleanup.get("if")
    assert "startsWith(github.ref, 'refs/heads/queue/')" in conditions
    assert train["permissions"] == {"contents": "read"}
    writers = [
        job_id
        for job_id, job in train["jobs"].items()
        if "write" in (job.get("permissions") or {}).values()
        or job.get("permissions") == "write-all"
    ]
    assert writers == [TRAIN_CLEANUP_JOB], writers
    assert cleanup["permissions"] == {"contents": "write"}
    step = workflow_step(cleanup, TRAIN_CLEANUP_STEP)
    assert "${{" not in step["run"], "pass refs through env, never interpolate"
    assert TRAIN_CLEANUP_JOB not in workflow_job(train, TRAIN_GATE_JOB)["needs"]


def test_train_cleanup_deletes_only_after_the_verdict() -> None:
    _assert_train_cleanup(_train_workflows()[MERGE_TRAIN_WORKFLOW])


@pytest.mark.parametrize(
    "mutation", ["drop-always", "second-writer", "drop-ref-guard", "interpolate", "gate-needs"]
)
def test_train_cleanup_drift_fails(mutation: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    cleanup = train["jobs"][TRAIN_CLEANUP_JOB]
    if mutation == "drop-always":
        cleanup["if"] = cleanup["if"].replace("always() && ", "")
    elif mutation == "second-writer":
        train["jobs"][TRAIN_GUARD_JOB]["permissions"] = {"contents": "write"}
    elif mutation == "drop-ref-guard":
        cleanup["if"] = f"always() && {TRAIN_NOT_DELETED}"
    elif mutation == "interpolate":
        step = workflow_step(cleanup, TRAIN_CLEANUP_STEP)
        step["run"] = step["run"].replace("$GITHUB_REF_NAME", "${{ github.ref_name }}")
    else:
        train["jobs"][TRAIN_GATE_JOB]["needs"].append(TRAIN_CLEANUP_JOB)
    with pytest.raises(AssertionError):
        _assert_train_cleanup(train)


def _run_cleanup(step: WorkflowNode, tmp_path: Path, ref_name: str, reply: str) -> tuple[int, str]:
    """Run the cleanup step with a fake gh that records calls and prints `reply`."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    gh = fake / "gh"
    gh.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{calls}"\n{reply}\n', encoding="utf-8")
    gh.chmod(0o755)
    result = run_bash(
        step["run"],
        env={
            "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_REF": f"refs/heads/{ref_name}",
            "GITHUB_REF_NAME": ref_name,
            "REPO": "microsoft/apm",
            "GH_TOKEN": "x",
        },
    )
    return result.returncode, calls.read_text(encoding="utf-8") if calls.exists() else ""


@pytest.mark.parametrize("ref", [case[0] for case in TRAIN_SCOPE_CASES])
def test_train_cleanup_deletes_exactly_the_refs_scope_accepts(tmp_path: Path, ref: str) -> None:
    train = _train_workflows()[MERGE_TRAIN_WORKFLOW]
    step = workflow_step(train["jobs"][TRAIN_CLEANUP_JOB], TRAIN_CLEANUP_STEP)
    scope = workflow_step(train["jobs"][TRAIN_SCOPE_JOB], TRAIN_SCOPE_STEP)
    accepted = (
        run_bash(
            scope["run"], env={"REF_NAME": ref, "GITHUB_OUTPUT": str(tmp_path / "out")}
        ).returncode
        == 0
    )
    code, calls = _run_cleanup(step, tmp_path, ref, "exit 0")
    assert code == 0
    assert calls == (
        f"api -X DELETE repos/microsoft/apm/git/refs/heads/{ref}\n" if accepted else ""
    )


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('echo \'{"message":"Reference does not exist"}\'; exit 1', 0),
        ("echo 'HTTP 403: Resource not accessible'; exit 1", 1),
    ],
)
def test_train_cleanup_tolerates_only_an_already_deleted_branch(
    tmp_path: Path, reply: str, expected: int
) -> None:
    step = workflow_step(
        _train_workflows()[MERGE_TRAIN_WORKFLOW]["jobs"][TRAIN_CLEANUP_JOB], TRAIN_CLEANUP_STEP
    )
    assert _run_cleanup(step, tmp_path, "queue/t0001/p1-full", reply)[0] == expected


def test_train_cleanup_without_the_ref_guard_deletes_main(tmp_path: Path) -> None:
    step = deepcopy(
        workflow_step(
            _train_workflows()[MERGE_TRAIN_WORKFLOW]["jobs"][TRAIN_CLEANUP_JOB],
            TRAIN_CLEANUP_STEP,
        )
    )
    lines = step["run"].splitlines()
    guard_end = next(i for i, line in enumerate(lines) if line.strip() == "fi")
    step["run"] = "\n".join(lines[guard_end + 1 :])
    assert "refs/heads/main" in _run_cleanup(step, tmp_path, "main", "exit 0")[1]


def test_lint_chain_rejects_non_pypi_lockfile_sources() -> None:
    """The lint chain runs the uv.lock source guard: a private index never reaches main."""
    runs = [str(step.get("run", "")).strip() for step in _lint_chain_steps()]
    assert "python3 scripts/check_uv_lock_sources.py" in runs


def test_lint_chain_has_one_owner() -> None:
    workflows = _train_workflows()
    _assert_lint_chain_single_owner(workflows["ci.yml"], workflows[MERGE_TRAIN_WORKFLOW])


def test_the_known_cells_closing_job_reads_closing_issues_in_every_tier() -> None:
    """H4's closingIssuesReferences query needs ``issues: read``; ci.yml's job asks for it
    and each tier1 caller of ci.yml (train, main push) grants it (#6777)."""
    workflows = _train_workflows()
    job = workflow_job(workflows["ci.yml"], "known-cells-closing")

    assert job["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read"}
    for name in (MERGE_TRAIN_WORKFLOW, "main-push-gate.yml"):
        tier = workflows[name]["jobs"]["tier1"]
        assert tier["uses"] == "./.github/workflows/ci.yml", name
        assert tier["permissions"].get("issues") == "read", name


@pytest.mark.parametrize("mutation", ["inline-lint", "inline-guard", "drop-action", "base"])
def test_lint_chain_owner_drift_fails(mutation: str) -> None:
    workflows = _train_workflows()
    ci, train = workflows["ci.yml"], workflows[MERGE_TRAIN_WORKFLOW]
    ruff = deepcopy(_lint_chain_steps()[0])
    if mutation == "inline-lint":
        ci["jobs"]["lint"]["steps"].append(ruff)
    elif mutation == "inline-guard":
        train["jobs"][TRAIN_GUARD_JOB]["steps"].append(ruff)
    elif mutation == "drop-action":
        steps = train["jobs"][TRAIN_GUARD_JOB]["steps"]
        steps[:] = [step for step in steps if step.get("uses") != LINT_CHAIN_ACTION]
    else:
        ci["jobs"]["lint"]["steps"][3]["with"]["base-sha"] = (
            "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}"
        )
    with pytest.raises(AssertionError):
        _assert_lint_chain_single_owner(ci, train)


# Main push gate (S28): every push to main runs ci.yml (Tier 1),
# ci-integration.yml (Tier 2) and lifecycle-security.yml through workflow_call,
# and one aggregate fails the run when any tier job fails. It must add no cache
# save to the default-branch scope.
MAIN_PUSH_GATE_WORKFLOW = "main-push-gate.yml"
MAIN_PUSH_GATE_JOB = "main-push-gate"
MAIN_PUSH_GATE_STEP = "Require every tier job"
LIFECYCLE_SECURITY_WORKFLOW = "lifecycle-security.yml"
MAIN_PUSH_CALLEES = {
    "tier1": "ci.yml",
    "tier2": "ci-integration.yml",
    "security": LIFECYCLE_SECURITY_WORKFLOW,
}
# The tiers that diff against the push base; the security cells take no input.
MAIN_PUSH_BASE_TIERS = ("tier1", "tier2")
MAIN_PUSH_BASE = "${{ needs.base.outputs.base_sha }}"
_NO_SAVE_VALUES = (False, "false", UV_SAVE_ON_PR_ONLY)
# A cache save step that never runs on push (main-push-gate and merge-train).
CACHE_SAVE_OFF_PUSH = "github.event_name != 'push'"


def _main_push_workflows() -> dict[str, WorkflowNode]:
    return {name: deepcopy(workflow) for name, workflow in _load_workflows().items()}


def _assert_main_push_gate(workflows: dict[str, WorkflowNode]) -> None:
    """Every push to main runs every Tier 1 and Tier 2 job and one aggregate turns main red."""
    caller = workflows[MAIN_PUSH_GATE_WORKFLOW]
    triggers = caller["on"]
    assert set(triggers) == {"push", "workflow_dispatch"}, sorted(triggers)
    assert triggers["push"] == {"branches": ["main"]}
    assert not triggers["workflow_dispatch"]
    assert caller["permissions"] == {"contents": "read"}
    assert caller["concurrency"] == {
        "group": "main-push-gate-${{ github.run_id }}",
        "cancel-in-progress": False,
    }
    called = {
        job_id: str(job["uses"]).removeprefix("./.github/workflows/")
        for job_id, job in caller["jobs"].items()
        if "uses" in job
    }
    assert called == MAIN_PUSH_CALLEES, called
    for job_id, name in called.items():
        tier, callee = caller["jobs"][job_id], workflows[name]
        assert "workflow_call" in _workflow_events(callee), name
        assert all(key not in tier for key in ("if", "continue-on-error")), job_id
        expected_with = {"base_sha": MAIN_PUSH_BASE} if job_id in MAIN_PUSH_BASE_TIERS else None
        assert tier["needs"] == ["base"] and tier.get("with") == expected_with, job_id
        assert tier["permissions"] == _permission_union(callee), job_id
        assert ("secrets." in json.dumps(callee["jobs"])) is ("secrets" in tier), job_id
        # Called jobs see the caller's push: these conditions all run on it.
        skipped = [jid for jid, job in callee["jobs"].items() if not _runs_on_merge_group(job)]
        assert not skipped, f"{name} jobs skip on a push to main: {skipped}"
        _assert_pr_runs_cancel_superseded_pushes_only(callee, name)
    lifecycle_shards = [
        job_id
        for job_id in workflows["ci.yml"]["jobs"]
        if job_id.startswith("lifecycle-smoke-shard-")
    ]
    assert lifecycle_shards, "the main push gate must cover the Lifecycle Smoke shards"
    assert MERGE_GROUP_INTEGRATION_JOB in workflows["ci-integration.yml"]["jobs"]
    gate = workflow_job(caller, MAIN_PUSH_GATE_JOB)
    assert gate["name"] == MAIN_PUSH_GATE_JOB and gate["if"] == "always()"
    assert "continue-on-error" not in gate
    others = [job_id for job_id in caller["jobs"] if job_id != MAIN_PUSH_GATE_JOB]
    assert sorted(gate["needs"]) == sorted(others), gate["needs"]
    step = workflow_step(gate, MAIN_PUSH_GATE_STEP)
    assert all(key not in step for key in ("if", "continue-on-error"))
    names = tuple(f"{job_id.upper()}_RESULT" for job_id in others)
    for job_id, name in zip(others, names, strict=True):
        assert step["env"].get(name) == f"${{{{ needs.{job_id}.result }}}}", name
    _assert_success_results(step, names)


def _main_push_reachable_steps(
    workflows: dict[str, WorkflowNode],
) -> dict[str, list[WorkflowNode]]:
    """Every step a push to main executes, through called workflows and local actions."""
    steps: dict[str, list[WorkflowNode]] = {}
    for job_id, job in workflows[MAIN_PUSH_GATE_WORKFLOW]["jobs"].items():
        uses = job.get("uses")
        if uses is None:
            steps[f"{MAIN_PUSH_GATE_WORKFLOW}:{job_id}"] = _run_steps(
                expand_local_actions(job, REPO_ROOT)
            )
            continue
        name = str(uses).removeprefix("./.github/workflows/")
        for callee_id, callee_job in workflows[name]["jobs"].items():
            steps[f"{name}:{callee_id}"] = _run_steps(expand_local_actions(callee_job, REPO_ROOT))
    return steps


def _saves_cache(step: WorkflowNode) -> bool:
    """Would this step save a cache on a push? Restore-only and disabled steps do not."""
    uses = str(step.get("uses", "")).partition("@")[0]
    with_block = step.get("with") or {}
    if uses == "actions/cache":
        return True
    if uses == "actions/cache/save":
        condition = _job_condition(step)
        return CACHE_SAVE_OFF_PUSH not in condition or "||" in condition
    if uses == "astral-sh/setup-uv":
        return with_block.get("enable-cache") is not False and (
            with_block.get("save-cache") not in _NO_SAVE_VALUES
        )
    if uses == "actions/setup-node":
        return "cache" in with_block or with_block.get("package-manager-cache") is not False
    return uses == "actions/setup-python" and "cache" in with_block


def _cache_saving_steps(steps_by_owner: dict[str, list[WorkflowNode]]) -> list[str]:
    return [
        f"{owner}:{step.get('name', step.get('uses'))}"
        for owner, steps in steps_by_owner.items()
        for step in steps
        if _saves_cache(step)
    ]


def test_main_push_gate_runs_every_tier1_job() -> None:
    _assert_main_push_gate(_main_push_workflows())


@pytest.mark.parametrize(
    "mutation",
    [
        "pull-request-target",
        "other-branch",
        "drop-need",
        "drop-always",
        "cancel",
        "skip-lifecycle-shard",
        "gate-tier1",
        "dispatch-input",
        "drop-tier2",
        "drop-security",
        "skip-security",
    ],
)
def test_main_push_gate_drift_fails(mutation: str) -> None:
    workflows = _main_push_workflows()
    caller = workflows[MAIN_PUSH_GATE_WORKFLOW]
    gate = caller["jobs"][MAIN_PUSH_GATE_JOB]
    if mutation == "pull-request-target":
        caller["on"]["pull_request_target"] = {"branches": ["main"]}
    elif mutation == "other-branch":
        caller["on"]["push"]["branches"].append("release/*")
    elif mutation == "drop-need":
        gate["needs"].remove("tier1")
    elif mutation == "drop-always":
        gate["if"] = "success()"
    elif mutation == "cancel":
        caller["concurrency"]["cancel-in-progress"] = True
    elif mutation == "skip-lifecycle-shard":
        workflows["ci.yml"]["jobs"]["lifecycle-smoke-shard-4"]["if"] = (
            "github.event_name == 'pull_request'"
        )
    elif mutation == "gate-tier1":
        caller["jobs"]["tier1"]["if"] = "github.event_name == 'workflow_dispatch'"
    elif mutation == "drop-tier2":
        del caller["jobs"]["tier2"]
        gate["needs"].remove("tier2")
    elif mutation == "drop-security":
        del caller["jobs"]["security"]
        gate["needs"].remove("security")
    elif mutation == "skip-security":
        workflows[LIFECYCLE_SECURITY_WORKFLOW]["jobs"]["lifecycle-security"]["if"] = (
            "github.event_name == 'pull_request'"
        )
    else:
        caller["on"]["workflow_dispatch"] = {"inputs": {"ref": {"type": "string"}}}
    with pytest.raises(AssertionError):
        _assert_main_push_gate(workflows)


def test_main_push_adds_no_default_branch_cache_save() -> None:
    steps = _main_push_reachable_steps(_main_push_workflows())
    assert any(owner.startswith("ci.yml:lifecycle-smoke-shard-") for owner in steps)
    assert f"ci-integration.yml:{MERGE_GROUP_INTEGRATION_JOB}" in steps
    assert _cache_saving_steps(steps) == []


@pytest.mark.parametrize(
    "mutation",
    [
        "uv-save",
        "actions-cache",
        "python-cache",
        "node-cache",
        "integration-save-on-push",
        "integration-uv-save",
    ],
)
def test_main_push_cache_save_fails(mutation: str) -> None:
    workflows = _main_push_workflows()
    shard = workflows["ci.yml"]["jobs"]["lifecycle-smoke-shard-4"]
    integration = workflows["ci-integration.yml"]["jobs"][MERGE_GROUP_INTEGRATION_JOB]
    if mutation == "integration-save-on-push":
        save = workflow_step(integration, "Save APM resolved git/HTTP fetches")
        save["if"] = "success() && steps.apm-cache.outputs.cache-hit != 'true'"
    elif mutation == "integration-uv-save":
        del workflow_step(integration, "Install uv")["with"]["save-cache"]
    elif mutation == "uv-save":
        del workflow_step(shard, "Install uv")["with"]["save-cache"]
    elif mutation == "actions-cache":
        shard["steps"] = [
            *shard["steps"],
            {"uses": "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "with": {}},
        ]
    elif mutation == "python-cache":
        workflow_step(shard, "Set up Python")["with"]["cache"] = "pip"
    else:
        del workflow_step(shard, "Set up Node.js")["with"]["package-manager-cache"]
    assert _cache_saving_steps(_main_push_reachable_steps(workflows))


# The tests/lifecycle/security cells (#5159 sat red on main for hours because
# they ran only nightly): every main push through the main push gate, and pull
# requests that touch any product code, the lifecycle harness or cells, the
# receipt ratchet or the dependency set. Linux only, as in the nightly
# lifecycle-full job; Windows and macOS run only the nightly journeys.
LIFECYCLE_SECURITY_JOB = "lifecycle-security"
LIFECYCLE_SECURITY_ROOT = "tests/lifecycle/security"
LIFECYCLE_SECURITY_PATHS = [
    "src/apm_cli/**",
    "tests/lifecycle/**",
    "tests/quality/test_promise_obligations.py",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/lifecycle-security.yml",
]
LIFECYCLE_SECURITY_TIMEOUT_MINUTES = 25  # about 2x the measured 12-minute run
LIFECYCLE_SECURITY_RUN_STEP = "Run the lifecycle security cells"
LIFECYCLE_SECURITY_RECEIPTS_STEP = "Require a receipt from every security witness"


def _assert_lifecycle_security_placement(workflows: Mapping[str, WorkflowNode]) -> None:
    """Security cells run on every main push (fail-closed) and on path-scoped PRs."""
    workflow = workflows[LIFECYCLE_SECURITY_WORKFLOW]
    triggers = workflow["on"]
    assert set(triggers) == {"pull_request", "workflow_call"}, sorted(triggers)
    assert triggers["pull_request"] == {
        "branches": ["main"],
        "paths": LIFECYCLE_SECURITY_PATHS,
    }, triggers["pull_request"]
    assert not triggers["workflow_call"], "the main push call takes no input"
    assert workflow.get("permissions") == {"contents": "read"}, workflow.get("permissions")
    _assert_pr_runs_cancel_superseded_pushes_only(workflow, LIFECYCLE_SECURITY_WORKFLOW)
    assert list(workflow["jobs"]) == [LIFECYCLE_SECURITY_JOB], list(workflow["jobs"])
    job = workflow_job(workflow, LIFECYCLE_SECURITY_JOB)
    assert all(key not in job for key in ("if", "continue-on-error")), job
    assert job.get("runs-on") == "ubuntu-24.04", job.get("runs-on")
    assert job.get("timeout-minutes") == LIFECYCLE_SECURITY_TIMEOUT_MINUTES, job.get(
        "timeout-minutes"
    )
    run = workflow_step(job, LIFECYCLE_SECURITY_RUN_STEP)
    assert all(key not in run for key in ("if", "continue-on-error")), run
    targets = _pytest_targets({"steps": [run]})
    assert targets == (LIFECYCLE_SECURITY_ROOT,), targets
    assert '-m "not live"' in run["run"], run["run"]
    receipts = workflow_step(job, LIFECYCLE_SECURITY_RECEIPTS_STEP)
    assert all(key not in receipts for key in ("if", "continue-on-error")), receipts
    assert receipts["env"]["APM_LIFECYCLE_RECEIPTS_REQUIRED"] == "1", receipts["env"]
    assert receipts["env"]["APM_LIFECYCLE_RECEIPTS_SCOPE"] == f"{LIFECYCLE_SECURITY_ROOT}/"
    assert receipts["env"]["APM_LIFECYCLE_RECEIPTS_DIR"] == run["env"]["APM_LIFECYCLE_RECEIPTS_DIR"]
    # The main push gate calls it as its own tier, so a security red is a main red.
    caller = workflows[MAIN_PUSH_GATE_WORKFLOW]
    tier = workflow_job(caller, "security")
    assert tier["uses"] == f"./.github/workflows/{LIFECYCLE_SECURITY_WORKFLOW}", tier["uses"]
    assert "security" in workflow_job(caller, MAIN_PUSH_GATE_JOB)["needs"]


def test_lifecycle_security_runs_on_main_pushes_and_scoped_prs() -> None:
    _assert_lifecycle_security_placement(_main_push_workflows())


@pytest.mark.parametrize(
    "mutation",
    ["drop-path", "drop-pr", "soft-run", "narrow", "receipts-off", "conditional", "uncalled"],
)
def test_lifecycle_security_placement_drift_fails(mutation: str) -> None:
    workflows = _main_push_workflows()
    workflow = workflows[LIFECYCLE_SECURITY_WORKFLOW]
    job = workflow["jobs"][LIFECYCLE_SECURITY_JOB]
    if mutation == "drop-path":
        workflow["on"]["pull_request"]["paths"].remove("src/apm_cli/**")
    elif mutation == "drop-pr":
        workflow["on"].pop("pull_request")
    elif mutation == "soft-run":
        workflow_step(job, LIFECYCLE_SECURITY_RUN_STEP)["continue-on-error"] = True
    elif mutation == "narrow":
        step = workflow_step(job, LIFECYCLE_SECURITY_RUN_STEP)
        step["run"] = step["run"].replace(
            LIFECYCLE_SECURITY_ROOT, f"{LIFECYCLE_SECURITY_ROOT}/test_egress.py"
        )
    elif mutation == "receipts-off":
        workflow_step(job, LIFECYCLE_SECURITY_RECEIPTS_STEP)["env"].pop(
            "APM_LIFECYCLE_RECEIPTS_REQUIRED"
        )
    elif mutation == "conditional":
        job["if"] = "github.event_name == 'pull_request'"
    else:
        workflows[MAIN_PUSH_GATE_WORKFLOW]["jobs"]["security"]["uses"] = (
            "./.github/workflows/ci.yml"
        )
    with pytest.raises((AssertionError, KeyError)):
        _assert_lifecycle_security_placement(workflows)


_EARLY_STOP_FLAGS = ("--maxfail", "-x", "--exitfirst")
# Env vars whose value reaches pytest as arguments: PYTEST_ADDOPTS is read by
# pytest itself, PYTEST_EXTRA_ARGS by scripts/test-integration.sh.
_PYTEST_ARG_ENV = ("PYTEST_ADDOPTS", "PYTEST_EXTRA_ARGS")


def _early_stopping_coverage_runs(workflows_dir: Path) -> list[str]:
    """Steps whose pytest arguments both collect coverage and stop early."""
    found: list[str] = []
    for path in sorted(workflows_dir.glob("*.yml")):
        if path.name.endswith(".lock.yml"):
            continue
        found.extend(_early_stopping_in(path.name, load_workflow(path)))
    return found


def _pytest_argument_tokens(
    workflow: WorkflowNode, job: WorkflowNode, step: WorkflowNode
) -> list[str]:
    """Every pytest argument one step can see, across run and inherited env.

    pytest merges PYTEST_ADDOPTS with its command line, so a coverage flag in
    one source and an early stop in another still stop the coverage run.
    """
    env = effective_env(workflow, job, step)
    tokens = [token for key in _PYTEST_ARG_ENV for token in str(env.get(key, "")).split()]
    for line in str(step.get("run", "")).replace("\\\n", " ").splitlines():
        words = line.split()
        if any("pytest" in word for word in words):
            tokens.extend(words)
    return tokens


def _early_stopping_in(name: str, workflow: WorkflowNode) -> list[str]:
    found: list[str] = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        for step in (job or {}).get("steps") or []:
            tokens = _pytest_argument_tokens(workflow, job, step)
            if not any(token.startswith("--cov") for token in tokens):
                continue
            stops = [
                token
                for token in tokens
                if token in _EARLY_STOP_FLAGS or token.startswith("--maxfail=")
            ]
            if stops:
                found.append(f"{name}:{job_id}:{step.get('name', step.get('uses'))}:{stops}")
    return found


def test_coverage_runs_never_stop_early() -> None:
    """A coverage run that stops at N failures uploads partial data or none (#4552)."""
    assert _early_stopping_coverage_runs(REPO_ROOT / ".github" / "workflows") == []


@pytest.mark.parametrize(
    "scope",
    ["extra-args", "step-addopts", "job-addopts", "workflow-addopts", "run-command"],
)
@pytest.mark.parametrize("flag", ["--maxfail 10", "--maxfail=1", "-x", "--exitfirst"])
def test_coverage_run_with_early_stop_fails(flag: str, scope: str) -> None:
    workflow = load_workflow(MERGE_GROUP_INTEGRATION_WORKFLOW)
    job = workflow_job(workflow, MERGE_GROUP_INTEGRATION_JOB)
    step = workflow_step(job, MERGE_GROUP_INTEGRATION_STEP)
    if scope == "extra-args":
        step["env"]["PYTEST_EXTRA_ARGS"] = f"{step['env']['PYTEST_EXTRA_ARGS']} {flag}"
    elif scope == "step-addopts":
        step["env"]["PYTEST_ADDOPTS"] = flag
    elif scope == "job-addopts":
        job.setdefault("env", {})["PYTEST_ADDOPTS"] = flag
    elif scope == "workflow-addopts":
        workflow.setdefault("env", {})["PYTEST_ADDOPTS"] = flag
    else:
        step["run"] = f"{step['run']}uv run pytest tests/integration {flag}\n"

    assert _early_stopping_in("ci-integration.yml", workflow)


MUTATION_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "mutation-pilot.yml"
MUTATION_STEP = "Mutate one owner and enforce its baseline"


def _assert_mutation_shards_enforce_every_owner(workflow: WorkflowNode) -> None:
    """One scheduled shard per owner, each enforcing its floor with a negative control (#4121)."""
    assert "schedule" in workflow["on"], "the floors must be enforced on a schedule"
    owners = workflow_job(workflow, "owners")
    listing = " ".join(str(step.get("run", "")) for step in owners["steps"])
    assert "scripts/run_mutation_pilot.py --list-owners" in listing
    shard = workflow_job(workflow, "mutation-pilot")
    assert "continue-on-error" not in shard and "if" not in shard
    assert shard["needs"] == "owners"
    strategy = shard["strategy"]
    assert strategy["fail-fast"] is False
    assert strategy["matrix"] == {"owner": "${{ fromJSON(needs.owners.outputs.keys) }}"}
    step = workflow_step(shard, MUTATION_STEP)
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"]["OWNER"] == "${{ matrix.owner }}"
    tokens = step["run"].replace("\\\n", " ").split()
    assert ("--owner", '"$OWNER"') in set(pairwise(tokens))
    assert "--negative-control" in tokens
    assert not {"--update-baseline", "--report-only", "--reuse-cache"} & set(tokens)
    for job in workflow["jobs"].values():
        for job_step in job.get("steps") or []:
            assert not str(job_step.get("uses", "")).startswith("actions/cache")
    _assert_mutation_setup_steps_fail_fast(workflow)
    concurrency = workflow["concurrency"]
    assert "${{ github.ref }}" in concurrency["group"], "a branch dispatch must not cancel main's"
    assert concurrency["cancel-in-progress"] is True


MUTATION_SETUP_STEPS = {
    "owners": ("Install uv",),
    "mutation-pilot": ("Install uv", "Install frozen development dependencies"),
}
MUTATION_SETUP_TIMEOUT_MINUTES = 5


def _assert_mutation_setup_steps_fail_fast(workflow: WorkflowNode) -> None:
    """A hung setup download must fail as its own named step, before the job limit (#5789)."""
    for job_id, step_names in MUTATION_SETUP_STEPS.items():
        job = workflow_job(workflow, job_id)
        for name in step_names:
            step = workflow_step(job, name)
            timeout = step.get("timeout-minutes")
            assert isinstance(timeout, int), f"{job_id}: '{name}' has no step timeout"
            assert timeout <= MUTATION_SETUP_TIMEOUT_MINUTES, (job_id, name, timeout)
            assert timeout < job["timeout-minutes"], (job_id, name, timeout)
            assert "continue-on-error" not in step, (job_id, name)


def test_mutation_shards_enforce_every_owner_floor() -> None:
    _assert_mutation_shards_enforce_every_owner(load_workflow(MUTATION_WORKFLOW))


@pytest.mark.parametrize(
    ("job_id", "step_name", "drift"),
    [
        ("owners", "Install uv", "unbounded"),
        ("owners", "Install uv", "job-limit-first"),
        ("mutation-pilot", "Install uv", "unbounded"),
        ("mutation-pilot", "Install frozen development dependencies", "unbounded"),
        ("mutation-pilot", "Install frozen development dependencies", "too-long"),
        ("mutation-pilot", "Install frozen development dependencies", "tolerated"),
    ],
)
def test_mutation_setup_hang_drift_fails(job_id: str, step_name: str, drift: str) -> None:
    workflow = load_workflow(MUTATION_WORKFLOW)
    job = workflow_job(workflow, job_id)
    step = workflow_step(job, step_name)
    if drift == "unbounded":
        del step["timeout-minutes"]
    elif drift == "job-limit-first":
        job["timeout-minutes"] = step["timeout-minutes"]
    elif drift == "too-long":
        step["timeout-minutes"] = MUTATION_SETUP_TIMEOUT_MINUTES + 1
    else:
        step["continue-on-error"] = True
    with pytest.raises(AssertionError):
        _assert_mutation_shards_enforce_every_owner(workflow)


@pytest.mark.parametrize(
    "mutation",
    [
        "no-negative-control",
        "soft-shard",
        "static-matrix",
        "no-schedule",
        "baseline-write",
        "shared-group",
    ],
)
def test_mutation_shard_drift_fails(mutation: str) -> None:
    workflow = load_workflow(MUTATION_WORKFLOW)
    shard = workflow_job(workflow, "mutation-pilot")
    step = workflow_step(shard, MUTATION_STEP)
    if mutation == "no-negative-control":
        step["run"] = step["run"].replace("--negative-control", "")
    elif mutation == "shared-group":
        workflow["concurrency"]["group"] = "mutation-testing-pilot"
    elif mutation == "soft-shard":
        shard["continue-on-error"] = True
    elif mutation == "static-matrix":
        shard["strategy"]["matrix"] = {"owner": ["update-plan"]}
    elif mutation == "no-schedule":
        del workflow["on"]["schedule"]
    else:
        step["run"] += " --update-baseline"
    with pytest.raises(AssertionError):
        _assert_mutation_shards_enforce_every_owner(workflow)


_HOME_ENV = (
    'import pytest\n\npytestmark = pytest.mark.xdist_group(name="home_env")\n\n\n'
    "def test_h():\n    pass\n"
)


@pytest.mark.parametrize(
    ("sources", "durations", "pole"),
    [
        (
            {"tests/integration/test_a.py": _ONE_TEST},
            {"tests/integration/test_a.py": 2000.0},
            2000.0,
        ),
        (
            {"tests/integration/test_g1.py": _HOME_ENV, "tests/integration/test_g2.py": _HOME_ENV},
            {"tests/integration/test_g1.py": 800.0, "tests/integration/test_g2.py": 800.0},
            1600.0,
        ),
    ],
    ids=["unmeasured-one-test-module", "unmeasured-modules-sharing-a-group"],
)
def test_unmeasured_work_keeps_its_serial_cost(
    sources: dict[str, str], durations: dict[str, float], pole: float
) -> None:
    plan = ci_sharding.partition_modules(sources, 1, durations)

    assert _integration_shard_loads(plan, durations, sources) == [(pole, pole)]
    with pytest.raises(AssertionError, match="integration shard 1"):
        _assert_integration_shard_budget(_integration_shard_loads(plan, durations, sources), 25)


def test_an_unmeasured_selector_of_a_partly_measured_split_module_keeps_its_pole() -> None:
    """A 4000s folded module total with only test_x measured: test_y holds ~2000s alone."""
    sources = {"tests/integration/test_a.py": _TWO_TESTS}
    durations = {"tests/integration/test_a.py": 4000.0, "tests/integration/test_a.py::test_x": 1.0}
    plan = ci_sharding.partition_modules(sources, 1, durations)

    (load,) = _integration_shard_loads(plan, durations, sources)

    assert load[1] >= 2000.0, load
