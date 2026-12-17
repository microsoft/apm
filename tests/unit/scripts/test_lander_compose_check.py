"""Lander compose check: which gates a landing needs, and what the PR's code sees.

The real-git landings are in tests/integration/test_lander_compose_check.py.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from scripts import lander_compose_check as lander

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-ci-validation-topology"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the lander runs on the POSIX release host only"
    ),
]


@pytest.mark.parametrize(
    ("load5", "other_linter", "workers"),
    [(0.5, False, 4), (15.99, False, 4), (16.0, False, 1), (30.0, False, 1), (0.5, True, 1)],
)
def test_the_arch_linter_uses_four_workers_only_on_a_quiet_host_with_no_other_linter(
    load5: float, other_linter: bool, workers: int
) -> None:
    chosen = lander.arch_workers(load=lambda: (0.0, load5, 0.0), running=lambda: other_linter)
    assert chosen == workers


def test_the_gate_env_is_an_allowlist_with_a_throwaway_home() -> None:
    lander_env = {
        "PATH": f"bin{os.pathsep}/usr/bin{os.pathsep}.{os.pathsep}",
        "LANG": "C.UTF-8",
        "HOME": "/home/lander",
        "XDG_CONFIG_HOME": "/home/lander/.config",
        "GH_CONFIG_DIR": "/home/lander/.config/gh",
        "GH_TOKEN": "secret",
        "GITHUB_TOKEN": "secret",
        "NPM_TOKEN": "secret",
        "ADO_APM_PAT": "secret",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "SSH_AUTH_SOCK": "/agent",
        "GIT_DIR": "/elsewhere",
    }
    tree = Path("/scratch/tree")
    home = Path("/scratch/home-x")

    env = lander.gate_env(tree, home, lander_env)

    assert env == {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "PYTHONPATH": f"{tree / 'src'}{os.pathsep}{tree}",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "XDG_CACHE_HOME": str(home),
        "XDG_DATA_HOME": str(home),
        "GH_CONFIG_DIR": str(home / "gh"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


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
            {"name": name, "conclusion": conclusion, "created_at": created, "run_started_at": "z"}
            for name, conclusion, created in runs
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


def test_duplication_covers_the_architecture_linter_and_a_src_landing_only() -> None:
    with_src = lander.default_steps("py", 1, [], [], True, "m" * 40, "/venv/bin/ruff")
    without = lander.default_steps("py", 1, [], [], False, "m" * 40, "/venv/bin/ruff")

    (pylint,) = [step.argv for step in with_src if step.name == "pylint"]
    assert pylint[-2:] == ("src/apm_cli/", "scripts/architecture_linter/")
    assert "pylint" not in [step.name for step in without]
