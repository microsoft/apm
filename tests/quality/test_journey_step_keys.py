"""Journey step keys of the runner (tests/lifecycle/journeys/test_journeys.py).

A step's ``outcome`` (has, lacks, absent) is checked under KEY on project, $HOME
and $APM_HOME paths, and a step ``env`` value may name a world path; J37 and E08
(G6, G7) assert user-scope durable state and point the admin seam with them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.journeys.test_journeys import JourneyRun, _step_env

RATCHET_TEST_SCOPE = "repository"

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


def test_a_step_outcome_is_checked_under_key(tmp_path: Path) -> None:
    """A step's ``outcome`` (has, lacks, absent) fails KEY on a user-scope file (J37, E08)."""
    from types import SimpleNamespace

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".claude.json").write_text('{"fetch": 1}', encoding="utf-8")
    world = SimpleNamespace(project=tmp_path / "project", home=home, apm_home=home / ".apm")
    stub = SimpleNamespace(world=world)
    step = {
        "n": 5,
        "outcome": {
            "has": {"$HOME/.claude/.claude.json": ['"my-srv"']},
            "lacks": {"$HOME/.claude/.claude.json": ['"fetch"']},
            "absent": ["$HOME/.claude"],
        },
    }
    facts = SimpleNamespace(step=step, text="", record=lambda *_a: None)

    problems = JourneyRun._key(stub, facts)

    assert len(problems) == 3, problems
    assert any("lacks '\"my-srv\"'" in p for p in problems), problems
    assert any("$HOME/.claude still exists" in p for p in problems), problems
    step["outcome"] = {"has": {"$HOME/.claude/.claude.json": ['"fetch"']}}
    assert JourneyRun._key(stub, facts) == []


def test_a_step_env_value_names_a_world_path(tmp_path: Path) -> None:
    """``$HOME/`` and ``$APM_HOME/`` env values resolve to the world's paths (E08 admin seam)."""
    from types import SimpleNamespace

    world = SimpleNamespace(project=tmp_path / "p", home=tmp_path / "h", apm_home=tmp_path / "a")
    step = {"env": {"A": "$HOME/admin/policy.yml", "B": "$APM_HOME/x", "C": "plain", "D": 1}}
    assert _step_env(world, step) == {
        "A": str(tmp_path / "h" / "admin" / "policy.yml"),
        "B": str(tmp_path / "a" / "x"),
        "C": "plain",
        "D": "1",
    }
