"""`apm audit --ci --policy` judges the team set install judges (#6655's promise).

PROMISE: P-INV-I3 -- `install` and `audit --ci` agree, with the same remediation:
with no apm.yml `targets:` the team is inferred from git (the committed lock and
tracked markers), and the compilation-target rule that refuses that team at install
fails the CI audit too, never a false green. A manifest-declared team is judged
exactly as before (the negative control).
"""

from __future__ import annotations

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I3")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_COPILOT_ONLY = (
    'name: copilot-only\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - copilot\n"
)


def _args(dev: Dev, result) -> tuple:
    return (dev.name, *result.command[-3:], result.returncode, result.stdout, result.stderr)


def _team(world: TeamWorld, *, declared: bool) -> Dev:
    """Ana's claude team commits its lock and .claude outputs; with *declared* False the
    team then drops `targets:` from apm.yml, so the team set is inferred from git."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team: claude")
    if not declared:
        manifest = (ana.project / "apm.yml").read_text("utf-8")
        ana.write("apm.yml", manifest.replace("targets: [claude]\n", ""))
        ana.commit_push("team: targets inferred from the committed lock")
    return ana


@pytest.mark.parametrize("declared", [False, True], ids=["inferred", "declared"])
def test_audit_ci_judges_the_team_install_judges(tmp_path, declared: bool) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, declared=declared)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_COPILOT_ONLY, encoding="utf-8")
    ana.env["APM_POLICY_SOURCE"] = str(policy)

    install = ana.apm("install")
    audit = ana.apm("audit", "--ci", "--policy", str(policy))

    args = (_args(ana, install), _args(ana, audit))
    assert install.returncode != 0 and "compilation" in install.stdout + install.stderr, args
    # The same rule refuses the same team at audit: no false green.
    assert audit.returncode != 0, args
    out = audit.stdout + audit.stderr
    assert "compilation-target" in out and "claude" in out, args
