"""Law A seed worlds: a command never removes or rewrites what its writer does not own.

Every command here runs through ``tests/lifecycle/driver.py``, which judges Law A
(``tests/lifecycle/law_a.py``) around it. The cells assert only that the command
completes: the red on a seed's pre-fix source is the law's ``LawAViolation``, not
an assertion copied from the seed's own cell.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5"),
]

_SKILL = "---\nname: {0}\ndescription: {0}\n---\nUse {0}.\n"
_INSTRUCTION = '---\napplyTo: "**"\ndescription: Team rule\n---\nWrite the failing test first.\n'


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-3:],
        result.returncode,
        result.stdout[-3000:],
        result.stderr[-3000:],
    )


def test_removing_the_last_team_harness_keeps_the_users_apm_yml_comments(tmp_path: Path) -> None:
    """Seed S1: `apm targets remove` empties a block ``targets:`` list; ruamel hangs the
    item's note and the trailing comment on the dropped item. The edit owns only
    ``targets``, so every comment stays (Law A, A4)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL.format("review"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\n"
        "targets:\n  - claude  # the team harness\n# a trailing user comment\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    first = ana.apm("install")
    assert first.returncode == 0, _args(ana, first)

    result = ana.apm("targets", "remove", "claude")

    assert result.returncode == 0, _args(ana, result)


@pytest.mark.parametrize(
    "spelling", ["./CLAUDE.local.md", "claude.LOCAL.md"], ids=["dot-slash", "case"]
)
def test_a_personal_compile_never_claims_a_path_the_team_lock_claims(
    tmp_path: Path, spelling: str
) -> None:
    """Seed 15 (#6761): the team lock claims CLAUDE.local.md in another spelling and the
    file is absent. A personal compile must not write it into the personal receipt or
    git-exclude it: a lock-claimed path is the team's (Law A, A2)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(".apm/instructions/team.instructions.md", _INSTRUCTION)
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("CLAUDE.md", "# Team\n")
    setup = ana.apm("compile")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    bob.write(
        "apm.lock.yaml",
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        "  - repo_url: owner/repo\n    resolved_ref: v1.0.0\n    deployed_files:\n"
        f"      - {spelling}\n",
    )

    result = bob.apm("compile")

    assert result.returncode == 0, _args(bob, result)


@pytest.mark.parametrize(
    ("field", "value"),
    [("sha256", None), ("root", None), ("root", "invalid"), ("roots", None)],
    ids=["no-hash", "null-root", "text-root", "no-roots"],
)
def test_a_reinstall_never_rewrites_a_personal_receipt_with_a_malformed_row(
    tmp_path: Path, field: str, value: object
) -> None:
    """Seed 14 (#6934): bob's personal receipt claims a force-added personal output, and
    one row is malformed. No reader can decode it, so it may claim every candidate,
    never none: a reinstall keeps the record's bytes (Law A, A7)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _SKILL.format("solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/solo\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    bob.git("add", "-f", ".agents/skills/solo/SKILL.md")
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    row = next(iter(data["receipt"]["files"].values()))
    if field == "roots":
        data["receipt"].pop("roots")
    elif value is None and field == "sha256":
        row.pop(field)
    else:
        row[field] = value
    state.write_text(json.dumps(data), encoding="utf-8")

    result = bob.apm("install")

    assert result.returncode == 0, _args(bob, result)
