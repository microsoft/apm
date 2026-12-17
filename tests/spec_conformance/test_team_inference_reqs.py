"""v0.1 target and lockfile requirements still hold when the team is inferred (#6616).

A shared project with no apm.yml ``targets:``: Ana (Claude Code) commits the lock,
so the team is inferred from its harness rows; Bob also uses Cursor, which deploys
as his personal harness. These cells bind the adopted v0.1 requirements that path
must keep, and req-tg-001 as amended by 0.1.103 (the inference itself).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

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


def _under(path: str, roots: set[str]) -> bool:
    return any(path == root or path.startswith(root + "/") for root in roots)


_SESSION_HOOK = (
    '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo t"}]}]}}\n'
)


def _inferred_team_with_personal_cursor(tmp_path: Path, *, hooks: bool = False):
    """Ana shares a project with no ``targets:`` (claude inferred from her committed
    lock); its packages are ``review`` and ``solo``, which declares ``targets:
    [claude]``. Bob, who also uses Cursor, installs; the run's world, Bob, the lock
    before his install, the files it wrote and the team's settings.json before it."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness=_TEAM)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    if hooks:
        ana.write("packages/review/.apm/hooks/session.json", _SESSION_HOOK)
    ana.write("packages/solo/apm.yml", f"name: solo\nversion: 1.0.0\ntargets: [{_TEAM}]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _SKILL.replace("review", "solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n    - path: ./packages/solo\n",
    )
    ana.commit_push("team harness")
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    bob: Dev = world.dev("bob", harness=_PERSONAL)
    lock_before = world.lock_bytes(bob)
    settings = bob.project / ".claude" / "settings.json"
    team_settings = settings.read_bytes() if settings.is_file() else None
    before = set(bob.snapshot())
    result = bob.apm("install")
    assert result.returncode == 0, result.stdout + result.stderr
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1, result.stdout
    assert f"{_TEAM} from apm.lock.yaml (team)" in selection[0], selection
    assert f"{_PERSONAL} yours" in selection[0], selection
    return SimpleNamespace(
        world=world,
        bob=bob,
        lock_before=lock_before,
        written=set(bob.snapshot()) - before,
        team_settings=team_settings,
    )


@pytest.mark.req("req-tg-002")
def test_an_inferred_team_and_a_personal_harness_deploy_only_under_registered_roots(
    tmp_path: Path,
) -> None:
    """With the team inferred from the lock and a personal Cursor, every file the
    install writes lies under a root the Registry records for an active target."""
    run = _inferred_team_with_personal_cursor(tmp_path)
    bob, written = run.bob, run.written
    allowed = _roots(_TEAM) | _roots(_PERSONAL)

    outside = sorted(
        path
        for path in written
        if path not in _BOOKKEEPING
        and not path.startswith(_BOOKKEEPING_DIRS)
        and not _under(path, allowed)
    )

    assert any(_under(path, _roots(_PERSONAL)) for path in written), sorted(written)
    assert not outside, f"writes outside the registered roots of {_TEAM}/{_PERSONAL}: {outside}"
    assert (bob.project / "apm.lock.yaml").is_file()


@pytest.mark.req("req-lk-020")
def test_a_personal_install_on_an_inferred_team_keeps_the_team_lock_rows(
    tmp_path: Path,
) -> None:
    """Bob's install deploys his personal Cursor files, and the lock still holds
    exactly the team's rows: no team path is dropped and no personal path is added."""
    run = _inferred_team_with_personal_cursor(tmp_path)
    bob, written = run.bob, run.written
    lock_after = run.world.lock_bytes(bob)
    personal = sorted(path for path in written if _under(path, _roots(_PERSONAL)))

    assert personal, sorted(written)
    assert all((bob.project / path).exists() for path in personal), personal
    assert lock_after == run.lock_before
    assert not any(path in (lock_after or b"").decode("utf-8") for path in personal)


@pytest.mark.req("req-tg-008")
def test_a_package_restricted_to_the_team_never_reaches_the_personal_harness(
    tmp_path: Path,
) -> None:
    """``solo`` declares ``targets: [claude]``: its effective target intersection
    holds only the inferred team, so Bob's personal Cursor receives ``review`` and
    never ``solo``."""
    run = _inferred_team_with_personal_cursor(tmp_path)
    bob, written = run.bob, run.written
    personal = [path for path in written if _under(path, _roots(_PERSONAL))]

    assert any("review" in path for path in personal), personal
    assert not any("solo" in path for path in personal), personal
    assert (bob.project / ".claude" / "skills" / "solo" / "SKILL.md").is_file(), sorted(written)


@pytest.mark.req("req-lk-021")
def test_a_personal_install_keeps_the_inferred_teams_merged_hook_config(
    tmp_path: Path,
) -> None:
    """The team's claude hook is merged into .claude/settings.json (a merge-based hook
    configuration); Bob's install with a personal Cursor keeps that config's bytes and
    writes no merged hook configuration for the personal harness."""
    run = _inferred_team_with_personal_cursor(tmp_path, hooks=True)
    settings = run.bob.project / KNOWN_TARGETS[_TEAM].root_dir / "settings.json"

    assert run.team_settings is not None and b"SessionStart" in run.team_settings
    assert settings.read_bytes() == run.team_settings
    assert not (run.bob.project / ".cursor" / "hooks.json").exists()


@pytest.mark.req("req-tg-001")
def test_the_inferred_team_is_what_the_committed_lock_records(tmp_path: Path) -> None:
    """req-tg-001 as amended by 0.1.103: with no ``targets:`` in a git working copy,
    the team is what the committed lockfile records (claude, named "from
    apm.lock.yaml (team)"), not what auto-detection finds on Bob's machine: his
    Cursor deploys as his personal harness and the lock records no Cursor row.
    (An untracked root marker in the checkout is #6607's own cell.)"""
    run = _inferred_team_with_personal_cursor(tmp_path)
    lock_after = (run.bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    personal_root = KNOWN_TARGETS[_PERSONAL].root_dir

    assert lock_after == (run.lock_before or b"").decode("utf-8")
    assert f"{personal_root}/" not in lock_after
    assert any(_under(path, _roots(_PERSONAL)) for path in run.written), sorted(run.written)
