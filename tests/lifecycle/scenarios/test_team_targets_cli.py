"""`apm targets add|remove`: the team changes its harness set from the CLI (Refs #6609, #5955).

The command edits apm.yml ``targets:`` only, so a team-set change is one reviewed
diff (T4); the next ``apm install`` deploys the added harness's team outputs or
cleans the removed one's, and the lockfile follows. (A teammate's personal
harness overlay surviving a team-set change is covered once #6608 lands.)
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-team.lock_follows_team_intent_only", "P-INV-I5"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team(world: TeamWorld, targets: str) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: {targets}\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command[-3:],
        result.returncode,
        result.stdout[-2000:],
        result.stderr[-800:],
    )


def _recorded_targets(lock: bytes | None) -> set[str]:
    rows = (yaml.safe_load(lock or b"") or {}).get("deployments") or []
    return {row["target"] for row in rows if isinstance(row, dict) and "target" in row}


def _declared(dev: Dev) -> list[str]:
    return list(yaml.safe_load((dev.project / "apm.yml").read_text(encoding="utf-8"))["targets"])


def test_adding_a_harness_is_one_apm_yml_diff_and_the_next_install_deploys_it(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    lock_before = world.lock_bytes(ana)
    before = ana.snapshot()
    claude_rows = _rows(lock_before, "claude")

    added = ana.apm("targets", "add", "cursor")

    args = _args(ana, added)
    assert added.returncode == 0, args
    assert [line[3:] for line in ana.status()] == ["apm.yml"], (ana.status(), args)
    assert _declared(ana) == ["claude", "cursor"], args
    assert world.lock_bytes(ana) == lock_before, args

    installed = ana.apm("install")

    args = _args(ana, installed)
    assert installed.returncode == 0, args
    oracles.harness_receives(ana, "cursor", ["review"], args=args)
    assert _recorded_targets(world.lock_bytes(ana)) >= {"claude", "cursor"}, args
    # The added harness is the only deployment change: the team's claude outputs and
    # their lock rows keep their bytes (#6683 review).
    after = ana.snapshot()
    claude = {path: digest for path, digest in before.items() if path.startswith(".claude/")}
    assert {path: after.get(path) for path in claude} == claude, args
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    cursor = [row["value"] for row in _rows(world.lock_bytes(ana), "cursor")]
    # apm.yml, the lock, the generated-file marks, and what the lock records for cursor.
    stray = {
        path
        for path in changed - {"apm.yml", "apm.lock.yaml", ".gitattributes"}
        if not any(path == value or path.startswith(f"{value}/") for value in cursor)
    }
    assert stray == set(), (sorted(changed), cursor, args)
    assert _rows(world.lock_bytes(ana), "claude") == claude_rows, args


def _rows(lock: bytes | None, target: str) -> list[dict]:
    rows = (yaml.safe_load(lock or b"") or {}).get("deployments") or []
    return [row for row in rows if isinstance(row, dict) and row.get("target") == target]


def test_removing_a_harness_cleans_its_team_outputs_and_lock_rows(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude, cursor]")
    claude_skill = ana.project / ".claude" / "skills" / "review" / "SKILL.md"
    claude_bytes = claude_skill.read_bytes()
    assert "cursor" in _recorded_targets(world.lock_bytes(ana))

    removed = ana.apm("targets", "remove", "cursor")

    args = _args(ana, removed)
    assert removed.returncode == 0, args
    assert [line[3:] for line in ana.status()] == ["apm.yml"], (ana.status(), args)
    assert _declared(ana) == ["claude"], args

    installed = ana.apm("install")

    args = _args(ana, installed)
    assert installed.returncode == 0, args
    assert "cursor" not in _recorded_targets(world.lock_bytes(ana)), args
    assert claude_skill.read_bytes() == claude_bytes, args
    assert not (ana.project / ".agents" / "skills" / "review" / "SKILL.md").exists(), args


@pytest.mark.parametrize("undeclared", ["", "target: null\n"], ids=["omitted", "null"])
def test_removing_from_an_undeclared_team_never_declares_an_empty_one(
    tmp_path: Path, undeclared: str
) -> None:
    """#6923 Copilot (team_targets.py:83): a project with no team declared, including a
    legacy null `target:`, keeps autodetecting. Removing a harness that is not a team
    target is refused and apm.yml keeps its bytes; it never becomes `targets: []`."""
    ana = TeamWorld(tmp_path).dev("ana", harness="claude")
    ana.write("apm.yml", f"name: team\nversion: 1.0.0\n{undeclared}")
    manifest = (ana.project / "apm.yml").read_bytes()

    refused = ana.apm("targets", "remove", "cursor")

    args = _args(ana, refused)
    assert refused.returncode == 2, args
    # The refusal is an error line the user can see as one (I8 exit contract, J34 S9).
    assert "[x] apm.yml declares no team targets" in refused.stderr, args
    assert (ana.project / "apm.yml").read_bytes() == manifest, args


def test_adding_a_present_harness_is_a_named_no_op(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    manifest = (ana.project / "apm.yml").read_bytes()

    again = ana.apm("targets", "add", "claude")

    args = _args(ana, again)
    assert again.returncode == 0, args
    assert (ana.project / "apm.yml").read_bytes() == manifest, args
    assert ana.status() == [], args
    assert "claude" in again.stdout + again.stderr, args


def test_removing_a_harness_keeps_and_names_a_team_output_the_user_edited(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude, cursor]")
    edited = ana.project / ".agents" / "skills" / "review" / "SKILL.md"
    assert edited.is_file()
    edited.write_text(_SKILL + "Local note.\n", encoding="utf-8")
    edited_bytes = edited.read_bytes()

    removed = ana.apm("targets", "remove", "cursor")
    assert removed.returncode == 0, _args(ana, removed)

    installed = ana.apm("install")

    args = _args(ana, installed)
    assert installed.returncode == 0, args
    assert edited.read_bytes() == edited_bytes, args
    assert ".agents/skills/review" in installed.stdout + installed.stderr, args


def test_a_teammates_prune_keeps_the_tracked_empty_lockfile(tmp_path: Path) -> None:
    """#6976 G1 S11: `apm uninstall` of the last package keeps an empty apm.lock.yaml
    (#3188) and the team commits it. A teammate who pulls that commit and runs
    `apm prune` keeps it too: the checkout stays clean."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0

    removed = ana.apm("uninstall", "./packages/review")
    assert removed.returncode == 0, _args(ana, removed)
    lock = (ana.project / "apm.lock.yaml").read_bytes()
    ana.commit_push("drop review")

    bob.pull()
    pruned = bob.apm("prune")

    args = _args(bob, pruned)
    assert pruned.returncode == 0, args
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, args
    assert bob.status() == [], (bob.status(), args)
