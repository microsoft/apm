"""Lander compose check: which gates a landing needs, and what the PR's code sees.

The real-git landings are in tests/integration/test_lander_compose_check.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts import lander_compose_check as lander

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]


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


def test_the_pr_code_never_sees_lander_credentials() -> None:
    lander_env = {
        "PATH": "/usr/bin",
        "HOME": "/home/lander",
        "GH_TOKEN": "secret",
        "GITHUB_TOKEN": "secret",
        "NPM_TOKEN": "secret",
        "ADO_APM_PAT": "secret",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "GIT_DIR": "/elsewhere",
    }
    tree = Path("/scratch/tree")

    env = lander.pr_env(tree, lander_env)

    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/home/lander",
        "PYTHONPATH": f"{tree / 'src'}{os.pathsep}{tree}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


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


ROOT = Path(__file__).resolve().parents[3]


def test_every_registry_gate_is_a_quality_module_of_this_checkout() -> None:
    assert lander.REGISTRY_GATES
    missing = [gate for gate in lander.REGISTRY_GATES if not (ROOT / gate).is_file()]
    assert missing == []


MODULES = {
    "tests/quality/test_a.py": "from tests.quality.taxonomy import behavioral_marker\n",
    "tests/quality/test_b.py": "BASELINE = 'complexity_baseline.json'\n",
    "tests/quality/test_c.py": "def test_c():\n    pass\n",
    "tests/quality/test_known_cell_closing.py": "from tests.quality import taxonomy\n",
}


@pytest.mark.parametrize(
    ("changed", "selected"),
    [
        (["docs/x.md", "src/apm_cli/x.py"], []),
        (["tests/quality/test_c.py"], ["tests/quality/test_c.py"]),
        (["tests/quality/test_gone.py"], []),  # deleted by the PR
        (["tests/quality/taxonomy.py"], ["tests/quality/test_a.py"]),
        (["tests/quality/complexity_baseline.json"], ["tests/quality/test_b.py"]),
        (["tests/quality/test_known_cell_closing.py"], []),  # a registry gate runs anyway
        (
            ["tests/quality/test_c.py", "tests/quality/taxonomy.py"],
            ["tests/quality/test_a.py", "tests/quality/test_c.py"],
        ),
    ],
)
def test_only_the_quality_modules_whose_inputs_changed_run(
    changed: list[str], selected: list[str]
) -> None:
    assert lander.quality_modules(changed, MODULES) == selected


def test_a_loaded_host_is_waited_out_before_anything_runs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    loads = iter([(30.0, 19.4, 15.0), (20.0, 16.5, 15.0), (9.0, 16.0, 15.0)])
    slept: list[float] = []

    lander.wait_for_load(load=lambda: next(loads), sleep=slept.append)

    assert slept == [30, 30]
    assert capsys.readouterr().out.splitlines() == [
        "[i] waiting: 5-minute load 19.4 > 16, sleeping 30s",
        "[i] waiting: 5-minute load 16.5 > 16, sleeping 30s",
    ]


def _runs(*runs: tuple[str, str, str]):
    return lambda path: {
        "workflow_runs": [
            {"name": name, "conclusion": conclusion, "run_started_at": started}
            for name, conclusion, started in runs
        ]
    }


@pytest.mark.parametrize(
    ("fetch", "started"),
    [
        (
            _runs(
                ("CI", "success", "2026-12-16T20:00:00Z"),
                ("CI", "success", "2026-12-16T21:00:00Z"),
                ("Merge Gate", "success", "2026-12-16T22:00:00Z"),
            ),
            "2026-12-16T21:00:00Z",
        ),
        (_runs(("CI", "failure", "2026-12-16T21:00:00Z")), None),
        (_runs(), None),
    ],
)
def test_the_fresh_ci_rule_starts_at_the_heads_latest_green_ci_run(fetch, started) -> None:
    assert lander.green_ci_started("abc123", fetch=fetch) == started
