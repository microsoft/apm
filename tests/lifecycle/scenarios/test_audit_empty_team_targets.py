"""``apm audit --ci`` reads a declared ``targets: []`` as declared, and an undeclared
team the way install infers it (#6968: E08 step 8, G1/J34 S2, J15 step 20).

Audit and install must agree on the team set: a target set install deploys
nothing for is never replayed into a harness root as drift.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.scenarios.test_team_empty import _evidence, _team
from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I3")]


def test_audit_ci_passes_after_removing_the_last_team_target(tmp_path: Path) -> None:
    """E08 step 8: `apm targets remove claude` writes targets: [] and retires the team
    files; audit --ci then agrees with `install --frozen` (no drift on deleted files)."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team on claude")
    assert ana.apm("targets", "remove", "claude").returncode == 0

    frozen = ana.apm("install", "--frozen")
    audit = ana.apm("audit", "--ci")

    assert frozen.returncode == 0, _evidence("ana", frozen)
    assert audit.returncode == 0, _evidence("ana", audit)


def test_audit_ci_passes_a_declared_empty_team_with_a_personal_harness(tmp_path: Path) -> None:
    """G1/J34 S2: a targets: [] repo whose developer has Claude Code installs personally;
    audit --ci judges the declared empty team, never the detected .claude/ root."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]")
    assert ana.apm("install").returncode == 0

    audit = ana.apm("audit", "--ci")

    assert audit.returncode == 0, _evidence("ana", audit)


def test_audit_ci_uses_install_team_inference_for_an_undeclared_team(tmp_path: Path) -> None:
    """J15 step 20: a fresh repo pins its untracked .claude/ skill with
    `init --discover --apply`; under CI, `install --no-frozen` infers team none (nothing
    shared in git names a harness) and deploys nothing. audit --ci agrees instead of
    replaying into .claude/ and reporting the skill's own source as drift."""
    world = TeamWorld(tmp_path)
    carol = world.dev("carol", harness="claude")
    carol.write(
        ".claude/skills/review/SKILL.md",
        "---\nname: review\ndescription: Review code.\n---\n\nReview the change.\n",
    )
    assert carol.apm("init", "--discover", "--apply", "--yes").returncode == 0
    carol.env["CI"] = "true"
    assert carol.apm("install", "--no-frozen").returncode == 0

    audit = carol.apm("audit", "--ci")

    out = audit.stdout + audit.stderr
    assert audit.returncode == 0, _evidence("carol", audit)
    assert "[x]" not in out, _evidence("carol", audit)
