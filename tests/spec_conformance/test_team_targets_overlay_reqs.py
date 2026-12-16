"""v0.1 target requirements still hold with a personal harness overlay (#6608).

A declared team (apm.yml ``targets: [claude]``) in a git clone whose developer
also uses Cursor: the install deploys the team set and the personal harness.
These cells bind only the v0.1 deploy-root requirements the overlay must keep;
what the overlay itself adds is the proposed 0.1.94 amendment
(test_personal_overlay_amendment_ahead.py, promise markers only).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_TEAM, _PERSONAL = "claude", "cursor"
# Files the install writes as project bookkeeping, not as a target's deploy.
_BOOKKEEPING = frozenset({"apm.yml", "apm.lock.yaml", ".gitattributes", ".gitignore"})
_BOOKKEEPING_DIRS = (".apm-local/", "packages/")


def _roots(name: str) -> set[str]:
    """Every deploy root the Target Registry records for *name* at project scope."""
    profile = KNOWN_TARGETS[name]
    roots = {profile.root_dir.rstrip("/")} if profile.root_dir else set()
    for mapping in profile.primitives.values():
        root = getattr(mapping, "deploy_root", None)
        if root:
            roots.add(root.rstrip("/"))
    return roots


def _install_with_personal_cursor(tmp_path: Path) -> tuple[Dev, set[str], set[str]]:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness=_TEAM)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{_TEAM}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    bob = world.dev("bob", harness=(_TEAM, _PERSONAL))
    before = set(bob.snapshot())
    result = bob.apm("install")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{_PERSONAL} yours" in result.stdout, result.stdout
    return bob, before, set(bob.snapshot()) - before


@pytest.mark.req("req-tg-002")
def test_a_personal_harness_deploys_only_under_its_registered_roots(tmp_path: Path) -> None:
    """With a personal Cursor beside the team's Claude, every file the install
    writes lies under a root the Registry records for one of the active targets."""
    bob, _before, written = _install_with_personal_cursor(tmp_path)
    allowed = _roots(_TEAM) | _roots(_PERSONAL)

    outside = sorted(
        path
        for path in written
        if path not in _BOOKKEEPING
        and not path.startswith(_BOOKKEEPING_DIRS)
        and not any(path == root or path.startswith(root + "/") for root in allowed)
    )

    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), sorted(written)
    assert not outside, f"writes outside the registered roots of {_TEAM}/{_PERSONAL}: {outside}"


@pytest.mark.req("req-tg-003")
def test_a_personal_harness_with_skills_gets_the_converged_skill_root(tmp_path: Path) -> None:
    """The personal Cursor supports skills, so the skill lands at
    .agents/skills/<name>/SKILL.md (cross-tool convergence), personal or not."""
    assert "skills" in KNOWN_TARGETS[_PERSONAL].primitives
    bob, _before, written = _install_with_personal_cursor(tmp_path)

    converged = ".agents/skills/review/SKILL.md"

    assert converged in written, sorted(written)
    assert (bob.project / converged).read_text(encoding="utf-8") == _SKILL
