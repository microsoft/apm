"""The team lockfile records only the team's harnesses (Refs #5955, verdict D2 + T1).

apm.yml ``targets:`` is the team set. A developer's own harnesses never enter
``apm.lock.yaml``; ``targets:`` absent infers the team set (#5955, team model v2);
``targets: []`` means the team commits no harness files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team(world: TeamWorld, targets: str | None, *, marker: str = "CLAUDE.md") -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(marker, "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    declared = "" if targets is None else f"targets: {targets}\n"
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{declared}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    return ana


def _evidence(who: str, result) -> tuple:
    return (
        who,
        result.command[-3:],
        result.returncode,
        result.stdout[-1500:],
        result.stderr[-800:],
    )


def test_a_one_off_target_never_enters_the_team_lock(tmp_path: Path) -> None:
    """Declared mode: a harness outside apm.yml targets: never enters the team lock.

    It deploys as the developer's personal harness (S4), so the team lockfile
    keeps its bytes; tests/lifecycle/scenarios/test_team_overlay.py proves the
    personal deploy and that it stays out of git."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    setup = ana.apm("install")
    assert setup.returncode == 0, _evidence("ana", setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    lock_before, before = world.lock_bytes(bob), bob.snapshot()

    result = bob.apm("install", "--target", "cursor")

    args = _evidence("bob", result)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert result.returncode == 0, args
    assert not [path for path in oracles.changed(before, bob.snapshot()) if path == "apm.yml"], args


def _kit(dev: Dev) -> Path:
    kit = dev.user_cwd / "kit"
    kit.mkdir()
    (kit / "SKILL.md").write_text(_SKILL.replace("review", "kit"), encoding="utf-8")
    return kit


def test_a_user_scope_target_is_never_a_team_refusal(tmp_path: Path) -> None:
    """Team targets are a project-manifest concept: `apm install -g --target claude`
    installs even when ~/.apm/apm.yml declares other targets:."""
    dev = TeamWorld(tmp_path).dev("ana", harness=("claude", "copilot"))
    (dev.home / ".apm" / "apm.yml").write_text(
        "name: me\nversion: 1.0.0\ntargets: [copilot]\n", encoding="utf-8"
    )

    result = dev.apm("install", str(_kit(dev)), "--target", "claude", scope="user")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert "not a team target" not in result.stdout + result.stderr, args
    assert (dev.home / ".claude" / "skills" / "kit" / "SKILL.md").is_file(), args


def test_a_project_without_a_manifest_takes_any_target(tmp_path: Path) -> None:
    """No apm.yml means no team set: `apm install <pkg> --target claude` installs."""
    dev = TeamWorld(tmp_path).dev("ana", harness="claude")
    assert not (dev.project / "apm.yml").exists()

    result = dev.apm("install", str(_kit(dev)), "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert "not a team target" not in result.stdout + result.stderr, args
    assert (dev.project / ".claude" / "skills" / "kit" / "SKILL.md").is_file(), args


def test_a_declared_target_given_by_flag_installs_and_locks(tmp_path: Path) -> None:
    """Negative control: --target naming a declared team target installs and locks it."""
    ana = _team(TeamWorld(tmp_path), "[claude, copilot]")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert ".claude/skills/review" in lock, args


def test_an_empty_target_list_deploys_for_the_team_nothing_and_says_so(tmp_path: Path) -> None:
    """targets: [] (req-mf-030): no team harness; ana's own claude is personal output,
    named as hers and kept out of apm.lock.yaml."""
    ana = _team(TeamWorld(tmp_path), "[]")
    before = ana.snapshot()

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team set refused: {args}"
    oracles.no_foreign_harness_writes(before, ana.snapshot(), own=["claude"], team=[], args=args)
    output = result.stdout + result.stderr
    assert "none from apm.yml targets: []" in output, f"empty team set not named: {args}"
    assert ".claude/" not in (ana.project / "apm.lock.yaml").read_text(encoding="utf-8"), args


def _personal_cursor_file(world: TeamWorld, bob: Dev) -> str:
    """The one skill file a personal cursor install writes for bob."""
    before = bob.snapshot()
    result = bob.apm("install", "--target", "cursor")
    assert result.returncode == 0, _evidence("bob", result)
    written = [
        path for path in oracles.changed(before, bob.snapshot()) if path.endswith("SKILL.md")
    ]
    assert len(written) == 1, written
    return written[0]


def test_force_never_overwrites_a_tracked_personal_destination(tmp_path: Path) -> None:
    """#6608 8eXZ through #6613: with team [claude], ``install --force --target cursor``
    keeps a personal destination git tracks byte for byte (the pre-write veto)."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    path = _personal_cursor_file(world, bob)
    bob.write(path, "# bob's committed copy\n")
    bob.git("add", "-f", path)
    bob.git("commit", "--quiet", "-m", "bob commits his copy")
    committed = (bob.project / path).read_bytes()

    result = bob.apm("install", "--force", "--target", "cursor")

    args = _evidence("bob", result)
    assert (bob.project / path).read_bytes() == committed, args
    assert "git tracks" in result.stdout + result.stderr, args


_LS_FILES_FAILS = """
import subprocess as _subprocess

_real_run = _subprocess.run


def _run(args, *rest, **kwargs):
    if isinstance(args, (list, tuple)) and "ls-files" in [str(arg) for arg in args]:
        return _subprocess.CompletedProcess(args, 128, b"", b"fatal: index file corrupt\\n")
    return _real_run(args, *rest, **kwargs)


_subprocess.run = _run
"""


def test_unknown_tracking_never_deletes_a_since_committed_personal_file(tmp_path: Path) -> None:
    """#6608 C3a through #6613: when ``git ls-files`` fails, ``targets remove --local``
    deletes nothing, so a receipted personal file committed since survives."""
    from tests.lifecycle import driver

    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    added = bob.apm("targets", "add", "--local", "cursor")
    assert added.returncode == 0, _evidence("bob", added)
    path = _personal_cursor_file(world, bob)
    bob.git("add", "-f", path)
    bob.git("commit", "--quiet", "-m", "bob commits the personal file")
    committed = (bob.project / path).read_bytes()

    result = driver.run(bob, ("targets", "remove", "--local", "cursor"), preload=_LS_FILES_FAILS)

    args = _evidence("bob", result)
    assert (bob.project / path).read_bytes() == committed, args
    assert "git could not say whether it is tracked" in result.stdout + result.stderr, args


def test_a_gitignore_negation_never_leaves_personal_output_stageable(tmp_path: Path) -> None:
    """#6608 (overlay exclusion) through #6613: a team .gitignore negation overrides
    .git/info/exclude, so the personal output is withheld and named, never left for an
    ordinary ``git add -A`` to stage."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    ana.write(".gitignore", "apm_modules/\n!/.agents/skills/review/SKILL.md\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install", "--target", "cursor")

    args = _evidence("bob", result)
    stageable = [line for line in bob.status() if ".agents/" in line]
    assert stageable == [], f"personal output left stageable: {stageable} {args}"


_RULE = "---\napplyTo: '**'\ndescription: Rule\n---\nFollow the rule.\n"


def test_a_deleted_tracked_personal_path_is_never_recreated(tmp_path: Path) -> None:
    """#6608 (tracked veto before the missing-path return) through #6613: with
    ``targets: []`` the team tracks .cursor/rules; a developer who deleted that file
    locally does not get it recreated by ``install --target cursor``."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]")
    ana.write("packages/rules/apm.yml", "name: rules\nversion: 1.0.0\n")
    ana.write("packages/rules/.apm/instructions/r.instructions.md", _RULE)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/rules\n")
    ana.write(".cursor/rules/r.mdc", "# the team's own rule\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    (bob.project / ".cursor" / "rules" / "r.mdc").unlink()

    result = bob.apm("install", "--target", "cursor")

    args = _evidence("bob", result)
    assert not (bob.project / ".cursor" / "rules" / "r.mdc").exists(), args


def test_a_personal_only_skill_is_never_recorded_as_team_output(tmp_path: Path) -> None:
    """#6608 (P3 shared-root retarget) through #6613: with team [copilot], a dependency
    restricted to [codex] deploys its skill for the developer's codex only, so the team
    lock records no copilot output for it."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(".github/copilot-instructions.md", "# Team\n")
    ana.write("packages/codexonly/apm.yml", "name: codexonly\nversion: 1.0.0\ntargets: [codex]\n")
    ana.write("packages/codexonly/.apm/skills/solo/SKILL.md", _SKILL.replace("review", "solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/codexonly\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="codex")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _evidence("bob", result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


_LOCAL_SKILL = "---\nname: house\ndescription: House rules\n---\nFollow the house rules.\n"


def test_an_empty_team_outside_git_never_locks_a_new_root_local_output(
    tmp_path: Path,
) -> None:
    """req-mf-030 (b)(c) without a personal overlay (a source archive): with targets: []
    a project-local skill a new install deploys never enters apm.lock.yaml, and the
    prior team records stay byte for byte (#6608 post_deps_local owner)."""
    import shutil

    import yaml

    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    shutil.rmtree(ana.project / ".git")
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    before = yaml.safe_load((ana.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    ana.write(".apm/skills/house/SKILL.md", _LOCAL_SKILL)

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    text = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "skills/house" not in text, f"a new root-local output entered the lock: {args}"
    after = yaml.safe_load(text)
    assert after.get("dependencies") == before.get("dependencies"), args
