"""``compilation.target.enforce`` and ``allow`` are judged independently (#6968).

With both rules set, ``allow`` is still judged once ``enforce`` passes: a team
selection that meets ``enforce`` but names a disallowed target fails
``apm audit --ci`` and a blocking ``apm install``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.scenarios.test_team_overlay import _args, _team_project
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]


_ALLOW_AND_ENFORCE = (
    'name: allow-and-enforce\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: copilot\n    allow:\n      - copilot\n      - claude\n"
)


def _allow_and_enforce_team(tmp_path: Path) -> Dev:
    world = TeamWorld(tmp_path / "team")
    _team_project(world, declared=("copilot", "cursor"))
    bob = world.dev("bob", harness="claude")
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_ALLOW_AND_ENFORCE, encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    return bob


def test_allow_is_judged_when_enforce_passes_in_audit_ci(tmp_path: Path) -> None:
    """#6968 add-on: [copilot, cursor] meets enforce: copilot, but allow [copilot, claude]
    refuses cursor, so audit --ci fails and names it."""
    bob = _allow_and_enforce_team(tmp_path)

    result = bob.apm("audit", "--ci")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert "cursor" in result.stdout + result.stderr, args


def test_allow_is_judged_when_enforce_passes_in_a_blocking_install(tmp_path: Path) -> None:
    """#6968 add-on: the same selection refuses a blocking install before any write."""
    bob = _allow_and_enforce_team(tmp_path)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert "cursor" in result.stdout + result.stderr, args
    assert not (bob.project / ".cursor" / "skills").exists(), args
