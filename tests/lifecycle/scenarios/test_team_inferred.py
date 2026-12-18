"""Inferred team mode through the real CLI (team model v2, Refs #5955, #6612).

A shared project without apm.yml ``targets:`` still has a team: the harnesses
its committed apm.lock.yaml records plus those whose root marker git tracks.
A developer's ``apm config target`` is a personal default; it never replaces
that inferred team, so the team lockfile stays byte-stable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-LAW-team.upgrade_is_silent"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _undeclared_team_project(
    world: TeamWorld, *, commit_lock: bool = True, commit_marker_first: bool = True
) -> Dev:
    """Ana (Claude Code) shares a project with no ``targets:`` in apm.yml.

    By default she commits CLAUDE.md before her first install, so claude is the
    team's from the start (an untracked folder is her own, INT on #6616)."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n" + ("" if commit_lock else "apm.lock.yaml\n"))
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    if commit_marker_first:
        ana.commit_push("team harness")
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-2:],
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def test_a_config_target_never_overrides_the_inferred_team(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "cursor")
    assert configured.returncode == 0, _args(bob, configured)
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args=args)
    output = f"{result.stdout}\n{result.stderr}"
    notices = [line for line in output.splitlines() if "Team harnesses inferred" in line]
    assert len(notices) == 1 and "claude" in notices[0], (notices, args)

    again = bob.apm("install")

    again_args = _args(bob, again)
    assert again.returncode == 0, again_args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=again_args)
    assert "Team harnesses inferred" not in again.stdout + again.stderr, again_args


def test_without_any_lock_the_tracked_harness_folders_are_the_team(tmp_path: Path) -> None:
    """INT on #6616 (7778116911): with no lock in HEAD or the clone (gitignored), the
    lock part is empty, so the team is the harness folders git tracks (CLAUDE.md);
    a config target stays this developer's personal default."""
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world, commit_lock=False)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "cursor")
    assert configured.returncode == 0, _args(bob, configured)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args=args)
    output = f"{result.stdout}\n{result.stderr}"
    notices = [line for line in output.splitlines() if "Team harnesses inferred" in line]
    assert len(notices) == 1 and "claude" in notices[0], (notices, args)
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: claude" in lock and "target: cursor" not in lock, args


def test_a_checkout_with_no_harness_folder_installs_to_the_home_harness(tmp_path: Path) -> None:
    """INT on #6616: no lock and no tracked harness folder (only AGENTS.md): the team
    is empty, and the developer's home harness installs as theirs, never refused."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("AGENTS.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team setup")
    dev = world.dev("dev", harness="claude")

    result = dev.apm("install")

    args = _args(dev, result)
    assert "No harness detected" not in result.stdout + result.stderr, args
    assert result.returncode == 0, args
    oracles.harness_receives(dev, "claude", ["review"], args=args)
    oracles.no_personal_files(dev, ["claude"], args=args)
    lock_first = world.lock_bytes(dev)

    again = dev.apm("install")

    assert again.returncode == 0, _args(dev, again)
    oracles.team_lock_stable(lock_first, world.lock_bytes(dev), who="dev", args=_args(dev, again))


def test_a_config_target_all_never_overrides_or_enters_the_inferred_team(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    configured = bob.apm("config", "set", "target", "all")
    assert configured.returncode == 0, _args(bob, configured)
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args=args)
    oracles.no_foreign_harness_writes(
        before, bob.snapshot(), own=["cursor"], team=["claude"], args=args
    )


def test_an_inferred_run_says_which_harness_is_the_teams_and_which_is_yours(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1, (selection, args)
    assert "claude from apm.lock.yaml (team)" in selection[0], (selection, args)
    assert "cursor yours" in selection[0] and "not in apm.lock.yaml" in selection[0], args


def test_committing_a_harness_folder_converges_every_clone_to_one_lock(tmp_path: Path) -> None:
    """INT on #6616: Ana installs before committing CLAUDE.md (claude is hers then), then
    commits it. That reviewed commit changes the team set, so each clone's next install
    converges the lock once, to the same bytes on every clone, and then it is stable."""
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world, commit_marker_first=False)
    bob, carol = world.dev("bob"), world.dev("carol")

    bob_run, carol_run = bob.apm("install"), carol.apm("install")

    args = (_args(bob, bob_run), _args(carol, carol_run))
    assert bob_run.returncode == 0 and carol_run.returncode == 0, args
    converged = world.lock_bytes(bob)
    assert converged is not None and converged == world.lock_bytes(carol), args
    assert "target: claude" in converged.decode("utf-8"), args
    oracles.harness_receives(bob, "claude", ["review"], args=args)

    again = bob.apm("install")

    assert again.returncode == 0, _args(bob, again)
    oracles.team_lock_stable(converged, world.lock_bytes(bob), who="bob", args=_args(bob, again))


_UNCOMMITTED = "folder is not committed"


def test_a_first_install_names_an_uncommitted_harness_folder_once(tmp_path: Path) -> None:
    """QL on #6616: no lock anywhere and an untracked .claude/: claude stays Ana's, and
    one [i] says how to share it (the catalog's targets add, then install and commit)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project")
    ana.write(".claude/settings.json", "{}\n")

    first, again = ana.apm("install"), ana.apm("install")

    args = (_args(ana, first), _args(ana, again))
    assert first.returncode == 0 and again.returncode == 0, args
    output = f"{first.stdout}\n{first.stderr}"
    hints = [line for line in output.splitlines() if _UNCOMMITTED in line]
    assert len(hints) == 1 and hints[0].startswith("[i]"), (hints, args)
    assert "claude" in hints[0] and "'apm targets add claude'" in hints[0], (hints, args)
    assert hints[0].isascii(), hints
    assert _UNCOMMITTED not in again.stdout + again.stderr, args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: claude" not in lock, lock  # boundary: no flag, no team row


def test_a_new_projects_explicit_target_selects_its_team(tmp_path: Path) -> None:
    """INT on #6616 (P01, HC-LIST-04): no lock anywhere and no targets:, an explicit
    --target is the user's choice of the team, as before team inference."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project")
    ana.write(".claude/settings.json", "{}\n")

    result = ana.apm("install", "--target", "claude")

    args = _args(ana, result)
    assert result.returncode == 0, args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: claude" in lock, (lock, args)
    assert _UNCOMMITTED not in result.stdout + result.stderr, args
    assert "(team): none" not in result.stdout + result.stderr, args
    oracles.harness_receives(ana, "claude", ["review"], args=args)


def test_an_existing_project_with_a_lock_gets_no_new_line(tmp_path: Path) -> None:
    """INT and QL on #6616 (T13): a pure upgrade (Ana's committed lock, Bob's fresh
    clone, plain `apm install`) asks nothing and prints no new line; the lock stays."""
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert _UNCOMMITTED not in result.stdout + result.stderr, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_without_the_flag_a_new_projects_detected_folder_stays_personal(tmp_path: Path) -> None:
    """QL's boundary on #6616: the same new project WITHOUT --target (detection only, an
    untracked .claude/) has no team: '(team): none', claude deploys as Ana's own, and
    apm.lock.yaml records no claude row. The explicit-flag rule never leaks here."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project")
    ana.write(".claude/settings.json", "{}\n")

    result = ana.apm("install")

    args = _args(ana, result)
    assert result.returncode == 0, args
    assert "(team): none" in result.stdout + result.stderr, args
    oracles.harness_receives(ana, "claude", ["review"], args=args)
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: claude" not in lock, (lock, args)


def test_a_committed_harness_folder_that_changes_the_team_is_named_once(tmp_path: Path) -> None:
    """INT on #6616: the team-set [i] prints once per clone for a team, and once more when a
    reviewed commit changes the inferred team (a newly committed harness folder); the next
    run is silent again."""
    world = TeamWorld(tmp_path)
    ana = _undeclared_team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("config", "set", "target", "claude").returncode == 0
    first, quiet = bob.apm("install"), bob.apm("install")
    ana.write(".github/copilot-instructions.md", "# Team\n")
    ana.commit_push("the team adds copilot")
    bob.pull()

    changed, again = bob.apm("install"), bob.apm("install")

    def notices(result) -> list[str]:
        out = f"{result.stdout}\n{result.stderr}"
        return [line for line in out.splitlines() if "Team harnesses inferred" in line]

    args = tuple(_args(bob, r) for r in (first, quiet, changed, again))
    assert all(r.returncode == 0 for r in (first, quiet, changed, again)), args
    assert len(notices(first)) == 1 and notices(quiet) == [], args
    assert len(notices(changed)) == 1 and "copilot" in notices(changed)[0], args
    assert notices(again) == [], args


def test_a_lock_recorded_harness_deploys_beside_a_tracked_folder(tmp_path: Path) -> None:
    """#6616 (Copilot targets.py:528, data): a lock recording claude plus only a tracked
    .cursor/ is the team {claude, cursor}; a fresh clone's plain install never drops the
    lock-recorded harness."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.claude/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project")
    setup = ana.apm("install", "--target", "claude")
    assert setup.returncode == 0, _args(ana, setup)
    ana.write(".cursor/rules/team.mdc", "team\n")
    ana.commit_push("team setup")
    bob = world.dev("bob")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.harness_receives(bob, "claude", ["review"], args=args)
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "target: claude" in lock, (lock, args)


def test_a_dry_run_says_it_previews_without_the_inferred_team(tmp_path: Path) -> None:
    """QL on #6616: inference needs git, which a preview never spawns; the dry run says
    so once instead of silently showing another selection, and writes nothing."""
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob")
    before = bob.snapshot()

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    assert result.returncode == 0, args
    said = [
        line
        for line in f"{result.stdout}\n{result.stderr}".splitlines()
        if "inferred from git at install time" in line
    ]
    assert len(said) == 1 and said[0].startswith("[i]"), (said, args)
    assert bob.snapshot() == before, args


def _new_project(world: TeamWorld, harness: str | None) -> Dev:
    ana = world.dev("ana", harness=harness)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project")
    return ana


def _lock_rows(dev: Dev) -> str:
    path = dev.project / "apm.lock.yaml"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_config_all_with_an_empty_team_installs_the_home_harness_as_yours(
    tmp_path: Path,
) -> None:
    """INT on #6616 (2): an empty inferred team is the team, so `apm config set target
    all` deploys no team harness and locks none; #6608 ignores `all` as a personal
    source, so the developer's home claude still installs, as theirs."""
    world = TeamWorld(tmp_path)
    ana = _new_project(world, "claude")
    assert ana.apm("config", "set", "target", "all").returncode == 0

    result = ana.apm("install")

    args = _args(ana, result)
    assert result.returncode == 0, args
    oracles.harness_receives(ana, "claude", ["review"], args=args)
    assert "target:" not in _lock_rows(ana), (_lock_rows(ana), args)


def test_a_config_all_with_an_empty_team_and_no_harness_locks_nothing(tmp_path: Path) -> None:
    """INT on #6616 (2): `all`, no team and no harness anywhere: the team line says none,
    nothing deploys as anyone's and the lock records no harness row."""
    world = TeamWorld(tmp_path)
    ana = _new_project(world, None)
    assert ana.apm("config", "set", "target", "all").returncode == 0

    result = ana.apm("install")

    args = _args(ana, result)
    assert "target:" not in _lock_rows(ana), (_lock_rows(ana), args)
    assert not (ana.project / ".claude").exists() and not (ana.project / ".cursor").exists()


def test_a_named_config_target_with_an_empty_team_installs_as_yours(tmp_path: Path) -> None:
    """INT on #6616 (2): a config default naming cursor, with an empty inferred team,
    deploys cursor as the developer's own and locks no harness row."""
    world = TeamWorld(tmp_path)
    ana = _new_project(world, None)
    assert ana.apm("config", "set", "target", "cursor").returncode == 0

    result = ana.apm("install")

    args = _args(ana, result)
    assert result.returncode == 0, args
    oracles.harness_receives(ana, "cursor", ["review"], args=args)
    assert "target:" not in _lock_rows(ana), (_lock_rows(ana), args)


def _first_install_hint(world: TeamWorld) -> tuple[Dev, str]:
    """Ana's new project: her first install runs before anything is committed, so her
    claude stays hers, and the install prints how to share it with the team."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    first = ana.apm("install")
    assert first.returncode == 0, _args(ana, first)
    hints = [line for line in first.stdout.splitlines() if "stays yours" in line]
    assert len(hints) == 1, _args(ana, first)
    return ana, hints[0]


def _quoted_apm_commands(text: str) -> list[str]:
    """Every 'apm ...' command quoted in *text*, in order (S137: no regex on output)."""
    commands, start = [], text.find("'apm ")
    while start != -1:
        end = text.find("'", start + 1)
        if end == -1:
            break
        commands.append(text[start + 1 : end])
        start = text.find("'apm ", end + 1)
    return commands


def test_the_share_hint_run_as_printed_converges_the_team_lock(tmp_path: Path) -> None:
    """O8a: every command the share hint prints, run as printed, then the commit it
    names: CI's frozen install passes, and the next install on any clone is a no-op."""
    world = TeamWorld(tmp_path)
    ana, hint = _first_install_hint(world)
    commands = _quoted_apm_commands(hint)
    assert commands, hint
    for command in commands:
        ran = ana.apm(*command.split()[1:])
        assert ran.returncode == 0, (hint, _args(ana, ran))
    ana.commit_push("team setup")
    lock_before = world.lock_bytes(ana)

    ci = world.ci()
    frozen = ci.apm("install", "--frozen")

    assert frozen.returncode == 0, (hint, _args(ci, frozen))
    again = ana.apm("install")
    assert again.returncode == 0, _args(ana, again)
    assert world.lock_bytes(ana) == lock_before, (hint, _args(ana, again))
    assert ana.status() == [], (hint, ana.status(), _args(ana, again))
    bob = world.dev("bob", harness="claude")
    joined = bob.apm("install")
    assert joined.returncode == 0, _args(bob, joined)
    assert world.lock_bytes(bob) == lock_before, (hint, _args(bob, joined))
    assert bob.status() == [], (hint, bob.status(), _args(bob, joined))


def _lines(result) -> list[str]:
    return f"{result.stdout}\n{result.stderr}".splitlines()


def test_a_run_whose_targets_are_the_team_keeps_todays_targets_line(tmp_path: Path) -> None:
    """I9 under upgrade silence (QL): when the run's targets are the inferred team, one
    Targets line keeps today's detection text (byte-stable on upgrade), and the once-per-
    clone team notice is the only line that names the inferred provenance."""
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK

    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    targets = [line for line in _lines(result) if "Targets:" in line]
    assert len(targets) == 1, args
    assert targets[0].startswith("[i] Targets: claude  (source: auto-detect from "), args
    inferred = [line for line in _lines(result) if "inferred from" in line]
    assert len(inferred) == 1 and f"inferred from {INFERRED_FROM_LOCK}: claude" in inferred[0]
    again = bob.apm("install")
    assert again.returncode == 0, _args(bob, again)
    assert not [line for line in _lines(again) if "inferred from" in line], _args(bob, again)


def test_a_run_with_a_personal_harness_names_the_split(tmp_path: Path) -> None:
    """I9's real part (QL): a personal harness joining the team never puts the whole set
    under one source; the Targets line names the team half by its inferred source."""
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK

    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    bob = world.dev("bob", harness=("claude", "cursor"))

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    targets = [line for line in _lines(result) if "Targets:" in line]
    assert len(targets) == 1, args
    assert targets[0].startswith(
        f"[i] Targets: claude, cursor  (source: claude from {INFERRED_FROM_LOCK}; cursor yours, "
    ), args
    assert "auto-detect" not in targets[0], args


def test_ci_frozen_of_an_inferred_team_prints_no_team_notice(tmp_path: Path) -> None:
    """I9 in CI (QL): no team notice, and today's one Targets line."""
    world = TeamWorld(tmp_path)
    _undeclared_team_project(world)
    ci = world.ci()

    frozen = ci.apm("install", "--frozen")

    args = _args(ci, frozen)
    assert frozen.returncode == 0, args
    targets = [line for line in _lines(frozen) if "Targets:" in line]
    assert len(targets) == 1, args
    assert targets[0].startswith("[i] Targets: claude  (source: auto-detect from "), args
    assert not [line for line in _lines(frozen) if "Team harnesses inferred" in line], args


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "untracked"])
def test_a_frozen_refusal_never_advises_deleting_a_committed_team_file(
    tmp_path: Path, committed: bool
) -> None:
    """Law A: Ana commits CLAUDE.md with the lock her first install wrote, so CI's frozen
    install refuses the unconverged lock. A committed skill is the team's file: the
    refusal says to record it, never to delete it. An untracked copy keeps today's
    advice (delete or move it aside)."""
    world = TeamWorld(tmp_path)
    ana, _hint = _first_install_hint(world)
    ana.git("add", "--force", *((".claude",) if committed else ()), "CLAUDE.md")
    ana.commit_push("team setup")
    ci = world.ci()
    if not committed:
        ci.write(".claude/skills/review/SKILL.md", _SKILL)

    frozen = ci.apm("install", "--frozen")

    args = _args(ci, frozen)
    assert frozen.returncode == 1, args
    output = frozen.stdout + frozen.stderr
    kept = [line for line in output.splitlines() if "Kept .claude/skills/review/SKILL.md" in line]
    tips = [line for line in output.splitlines() if "Tip:" in line]
    assert len(tips) == 1 and "'apm install --no-frozen'" in tips[0], args
    assert (ci.project / ".claude/skills/review/SKILL.md").read_text(encoding="utf-8") == _SKILL
    if committed:
        assert kept == [], args
        assert "move it aside" not in output.lower(), args
        assert ".claude/skills/review stays as it was" in tips[0], args
    else:
        assert len(kept) == 1 and "move it aside if it is not yours to keep" in kept[0], args


_MCP_MANIFEST = (
    "name: team\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: local-echo\n"
    "      registry: false\n      transport: stdio\n      command: echo\n      args: [hi]\n"
)


@pytest.mark.parametrize("shape", ["detected", "stated-target", "tracked-marker"])
def test_an_empty_team_gives_a_personal_harness_no_shared_mcp_file(
    tmp_path: Path, shape: str
) -> None:
    """D4 (QL): with an empty inferred team, a detected personal claude gets the
    package's files but no shared .mcp.json and no team lock row, and the run says so.
    Controls: a stated --target claude selects claude, and a new project's first install
    whose claude is the team's (a git-tracked .claude/) still configures its MCP."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write("apm.yml", _MCP_MANIFEST)
    ana.write(".apm/instructions/rule.instructions.md", "---\napplyTo: '**'\n---\n# rule\n")
    if shape == "tracked-marker":
        ana.write(".claude/settings.json", "{}\n")
    ana.git("add", "-A")
    ana.git("commit", "--quiet", "-m", "team")
    (ana.project / ".claude").mkdir(exist_ok=True)

    result = ana.apm("install", *(("--target", "claude") if shape == "stated-target" else ()))

    args = _args(ana, result)
    assert result.returncode == 0, args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    if shape != "detected":
        assert (ana.project / ".mcp.json").is_file(), args
        assert "target: mcp" in lock, (lock, args)
        return
    assert not (ana.project / ".mcp.json").exists(), args
    assert "target: mcp" not in lock, (lock, args)
    assert (
        "[i] MCP servers are not configured for claude: a personal target gets the "
        "package's files, and APM writes MCP config only for the team's targets."
    ) in result.stdout.splitlines(), args
    assert "Targeting specific" not in result.stdout, args


_NO_CHANGES_ON_PROMOTION = KnownFailure(
    "#6609",
    "a git-tracking promotion adds a team lock row yet prints 'No changes'",
    r"No changes -- install state already up to date",
)


@_NO_CHANGES_ON_PROMOTION.mark()
def test_a_promotion_by_git_tracking_names_the_lock_update(tmp_path: Path) -> None:
    """D7 (QL): committing a harness folder makes it the team's, so the next install adds
    its lock row. The summary must name that change, never 'No changes' (I9)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write("apm.yml", "name: team\nversion: 1.0.0\n")
    ana.write(".apm/instructions/rule.instructions.md", "---\napplyTo: '**'\n---\n# rule\n")
    ana.git("add", "-A")
    ana.git("commit", "--quiet", "-m", "team")
    (ana.project / ".claude").mkdir()
    first = ana.apm("install")
    assert first.returncode == 0, _args(ana, first)
    ana.commit_push("lock")
    ana.write(".claude/settings.json", "{}\n")
    ana.commit_push("share claude")
    before = world.lock_bytes(ana)

    result = ana.apm("install")

    args = _args(ana, result)
    assert result.returncode == 0, args
    assert world.lock_bytes(ana) != before, args
    assert "No changes -- install state already up to date" not in result.stdout, args
