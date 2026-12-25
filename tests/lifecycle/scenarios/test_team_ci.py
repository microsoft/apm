"""CI judges the team contract only (team adoption T12, Refs #5955).

The team set is apm.yml ``targets:`` (or, for an existing project without one,
what its committed lock records). A developer's personal harness overlay lives
in local receipts outside git: ``apm audit --ci`` and ``apm install --frozen``
never fail on it, and ``apm pack`` never ships it. CI itself is harness-free:
it deploys exactly the team contract, never prompts and never writes the lock.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

from apm_cli.install.harness_overlay import load_receipt, state_path
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-LAW-team.ci_judges_team_set_only"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team_project(world: TeamWorld, *, declared: tuple[str, ...] | None = ("claude",)) -> Dev:
    """Ana (Claude Code) sets up the shared project and pushes it with its lockfile.

    ``declared=None`` writes no ``targets:`` (an existing, inferred project).
    """
    ana = world.dev("ana", harness="claude")
    targets = "" if declared is None else f"targets: [{', '.join(declared)}]\n"
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\nlicense: MIT\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-3:],
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def _with_overlay(world: TeamWorld) -> Dev:
    """Bob uses Cursor: his install deploys the team skill as a personal overlay."""
    bob = world.dev("bob", harness="cursor")
    installed = bob.apm("install")
    assert installed.returncode == 0, _args(bob, installed)
    oracles.harness_receives(bob, "cursor", ["review"], args=_args(bob, installed))
    return bob


def _names_personal(result, harness_dir: str = ".cursor") -> bool:
    return harness_dir in result.stdout + result.stderr


def test_audit_ci_passes_with_a_personal_overlay_deployed(tmp_path: Path) -> None:
    """A personal harness overlay never fails ``apm audit --ci``, and audit names none of it."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    audit = bob.apm("audit", "--ci")

    args = _args(bob, audit)
    assert audit.returncode == 0, args
    assert not _names_personal(audit), args
    assert bob.snapshot() == before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_audit_ci_never_counts_personal_files_as_unmanaged(tmp_path: Path) -> None:
    """Under ``unmanaged_files: deny``, files the personal receipt records are APM's, not strays.

    The policy still governs the directories: a hand-made stray beside them fails.
    """
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    personal = sorted(load_receipt(bob.project))
    assert personal, "no personal receipt"
    roots = sorted({path.split("/", 1)[0] for path in personal})
    policy = _deny_policy(bob, roots)

    audit = bob.apm("audit", "--ci", "-f", "json", "--policy", str(policy))

    args = _args(bob, audit)
    failed = _failed_checks(audit)
    assert audit.returncode == 0, (failed, args)
    assert not [path for path in personal if path in audit.stdout + audit.stderr], args
    stray = f"{roots[0]}/stray-by-hand.md"
    bob.write(stray, "not APM's\n")
    flagged = bob.apm("audit", "--ci", "--policy", str(policy))
    assert flagged.returncode == 1, _args(bob, flagged)
    assert "stray-by-hand.md" in flagged.stdout + flagged.stderr, _args(bob, flagged)


def test_a_personal_file_the_team_now_tracks_is_unmanaged_again(tmp_path: Path) -> None:
    """A receipt path that git tracks after a pull is the team's, not this clone's:
    without a lock claim it fails ``unmanaged_files: deny``, as in a fresh CI clone.
    The files still personal stay hidden."""
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    bob = _with_overlay(world)
    personal = sorted(load_receipt(bob.project))
    shared, *still_personal = personal
    roots = sorted({path.split("/", 1)[0] for path in personal})
    policy = _deny_policy(bob, roots)
    ana.write(shared, (bob.project / shared).read_text(encoding="utf-8"))
    ana.commit_push("commit a copy of bob's personal file")
    bob.pull()
    assert shared in load_receipt(bob.project), "precondition: still in bob's receipt"

    audit = bob.apm("audit", "--ci", "--policy", str(policy))

    args = _args(bob, audit)
    assert audit.returncode == 1, args
    assert shared in audit.stdout + audit.stderr, args
    assert not [path for path in still_personal if path in audit.stdout + audit.stderr], args


def _deny_policy(dev: Dev, roots: list[str]) -> Path:
    policy = dev.project.parent / "apm-policy.yml"
    policy.write_text(
        "name: org\nversion: '1.0'\nenforcement: block\n"
        f"unmanaged_files:\n  action: deny\n  directories: [{', '.join(roots)}]\n",
        encoding="utf-8",
    )
    return policy


def _failed_checks(result) -> list[str]:
    return [c["name"] for c in json.loads(result.stdout)["checks"] if not c["passed"]]


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
def test_a_forged_receipt_never_hides_a_stray_file(tmp_path: Path) -> None:
    """A receipt whose root identity is not this worktree's is ignored: the stray still fails."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    personal = sorted(load_receipt(bob.project))
    roots = sorted({path.split("/", 1)[0] for path in personal})
    policy = _deny_policy(bob, roots)
    stray = f"{roots[0]}/stray-by-hand.md"
    bob.write(stray, "not APM's\n")
    state = state_path(bob.project)
    forged = json.loads(state.read_text(encoding="utf-8"))
    forged["receipt"]["roots"] = {root: [0, 0] for root in forged["receipt"]["roots"]}
    forged["receipt"]["files"][stray] = {"harness": "cursor", "sha256": "0" * 64}
    state.write_text(json.dumps(forged), encoding="utf-8")

    audit = bob.apm("audit", "--ci", "-f", "json", "--policy", str(policy))

    args = _args(bob, audit)
    assert audit.returncode == 1, args
    assert "unmanaged-files" in _failed_checks(audit), args
    assert "stray-by-hand.md" in audit.stdout, args
    # A foreign receipt exempts nothing: the otherwise-valid receipted files (right
    # digest, managed exclude line) are unmanaged too (Copilot :180, a real control).
    assert [path for path in personal if path in audit.stdout], args


def _team_files(dev: Dev) -> list[str]:
    lock = yaml.safe_load((dev.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    return sorted(path for dep in lock["dependencies"] for path in dep.get("deployed_files", []))


def test_audit_ci_still_fails_a_hand_edited_lock(tmp_path: Path) -> None:
    """Negative control: the team view still bites when the committed lock is edited by hand."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    lock = bob.project / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    record = next(record for record in data["deployments"] if record.get("content_hash"))
    edited = record["value"]
    record["content_hash"] = "sha256:" + "0" * 64
    lock.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    audit = bob.apm("audit", "--ci", "-f", "json")

    args = _args(bob, audit)
    assert audit.returncode == 1, args
    assert "content-integrity" in _failed_checks(audit), args
    assert edited in audit.stdout, args


def test_audit_ci_still_fails_a_deleted_team_file(tmp_path: Path) -> None:
    """Negative control: a team file the lock records, deleted beside an overlay, fails CI."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    team = [path for path in _team_files(bob) if (bob.project / path).is_file()]
    assert team, "no team file deployed"
    (bob.project / team[0]).unlink()

    audit = bob.apm("audit", "--ci", "-f", "json")

    args = _args(bob, audit)
    assert audit.returncode == 1, args
    assert "deployed-files-present" in _failed_checks(audit), args
    assert team[0] in audit.stdout, args


def test_frozen_install_passes_with_a_personal_overlay_deployed(tmp_path: Path) -> None:
    """``apm install --frozen`` judges the team set; the overlay neither fails nor leaks into the lock."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    lock_before = world.lock_bytes(bob)

    frozen = bob.apm("install", "--frozen")

    args = _args(bob, frozen)
    assert frozen.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)


def test_ci_deploys_exactly_the_declared_team_set_without_a_harness(tmp_path: Path) -> None:
    """CI (CI=true, empty HOME, no harness): team-only deploy, lock bytes unchanged, audit clean."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    _with_overlay(world)
    ci = world.ci()
    before, lock_before = ci.snapshot(), world.lock_bytes(ci)

    installed = ci.apm("install")
    audit = ci.apm("audit", "--ci")

    args = _args(ci, installed)
    assert installed.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(ci), who="ci", args=args)
    oracles.ci_team_only(before, ci.snapshot(), ["claude"], args=args)
    assert audit.returncode == 0, _args(ci, audit)


def test_ci_frozen_of_an_existing_inferred_project_is_unchanged(tmp_path: Path) -> None:
    """Seamless migration: a project with no ``targets:`` keeps its CI exactly as today.

    The team set is what the committed lock records (P-COMPAT-bot-B5); CI never
    refuses an existing project.
    """
    world = TeamWorld(tmp_path)
    _team_project(world, declared=None).converge()  # D2: the committed marker is the team's
    ci = world.ci()
    before, lock_before = ci.snapshot(), world.lock_bytes(ci)

    installed = ci.apm("install")

    args = _args(ci, installed)
    assert installed.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(ci), who="ci", args=args)
    oracles.ci_team_only(before, ci.snapshot(), ["claude"], args=args)


def test_ci_frozen_passes_once_ana_follows_the_printed_share_remedy(tmp_path: Path) -> None:
    """TEAM-INFERENCE remedy (D2, QL triage; fixed by #7008 O8a): Ana's first install runs
    before CLAUDE.md is tracked, so claude stays hers and one line says how to share it.
    Once she runs every command it prints and commits, a fresh CI install must pass, name
    its source once, and never tell CI to move aside a team file her share committed."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\nlicense: MIT\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    first = ana.apm("install")
    hints = [line for line in first.stdout.splitlines() if "stays yours" in line]
    assert first.returncode == 0 and len(hints) == 1, _args(ana, first)
    commands = oracles.quoted_apm_commands(hints[0])
    # 358d0287's remedy, never 'commit the folder' (which left CI frozen red).
    assert commands == ["apm targets add claude", "apm install"], hints
    assert "commit apm.yml and apm.lock.yaml" in hints[0], hints
    for command in commands:  # every command the hint prints, as printed
        ran = ana.apm(*command.split()[1:])
        assert ran.returncode == 0, (hints, _args(ana, ran))
    ana.commit_push("team setup, sharing claude as the install advised")
    ci = world.ci()

    installed = ci.apm("install")

    args = _args(ci, installed)
    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, (
        "following the printed share remedy leaves CI frozen red",
        args,
    )
    assert "move it aside" not in output, args
    sources = [
        line for line in output.splitlines() if "Targets:" in line or "inferred from" in line
    ]
    assert len(sources) == 1, (sources, args)


def test_ci_with_nothing_to_infer_names_the_team_declaration(tmp_path: Path) -> None:
    """No ``targets:``, no lock harness records, no tracked marker: CI never guesses (D2)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("project with nothing to infer a harness from")
    ci = world.ci()
    before = ci.snapshot()

    installed = ci.apm("install")

    args = _args(ci, installed)
    assert installed.returncode == 2, args
    text = installed.stdout + installed.stderr
    assert "declare in apm.yml" in text and "targets:" in text, args
    assert ci.snapshot() == before, args
    assert world.lock_bytes(ci) is None, args


def _archive_names(path: Path) -> list[str]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()
    with tarfile.open(fileobj=io.BytesIO(path.read_bytes())) as archive:
        return archive.getnames()


def test_a_pack_never_ships_a_personal_overlay_file(tmp_path: Path, lifecycle_world) -> None:
    """``apm pack`` is lock-driven: Bob's personal Cursor files never enter the bundle."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    spec = world.packages["p-skill:git"].spec
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("apm.yml", "name: team\nversion: 1.0.0\nlicense: MIT\ntargets: [claude]\n")
    setup = ana.apm("install", spec)
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    installed = bob.apm("install")
    assert installed.returncode == 0, _args(bob, installed)
    personal = sorted(load_receipt(bob.project))
    assert personal, ("no personal receipt", _args(bob, installed))
    out = bob.project.parent / "dist"

    packed = bob.apm("pack", "--archive", "--output", str(out))

    args = _args(bob, packed)
    assert packed.returncode == 0, (packed.stderr[-3000:], packed.stdout[-3000:])
    bundles = [path for path in out.rglob("*") if path.is_file()]
    assert bundles, args
    names = [name for bundle in bundles for name in _archive_names(bundle)]
    assert names, args
    shipped = [name for name in names if any(name.endswith(path) for path in personal)]
    assert not shipped, (shipped, personal, args)


@pytest.mark.parametrize("linked", [".git/apm", ".git/apm/harness-overlay.json"])
def test_a_linked_overlay_state_never_aborts_a_team_audit(tmp_path: Path, linked: str) -> None:
    """QL (#6628 FWKPb): a link on the personal state path is named once and grants no
    personal exemption; ``apm audit --ci`` still judges the team surface and passes a
    clean team-only checkout (C3i's OverlayStateUnreadable owner), never a traceback."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob")
    installed = bob.apm("install")
    assert installed.returncode == 0, _args(bob, installed)
    policy = _deny_policy(bob, [".claude"])
    real = tmp_path / "elsewhere"
    if linked == ".git/apm":
        (bob.project / ".git" / "apm").mkdir(exist_ok=True)
        (bob.project / ".git" / "apm").rename(real)
        (bob.project / ".git" / "apm").symlink_to(real, target_is_directory=True)
    else:
        (bob.project / ".git" / "apm").mkdir(exist_ok=True)
        real.write_text("{}\n", encoding="utf-8")
        (bob.project / linked).symlink_to(real)

    audit = bob.apm("audit", "--ci", "--policy", str(policy))

    args = _args(bob, audit)
    assert "Traceback" not in audit.stdout + audit.stderr, args
    assert audit.returncode == 0, args
    assert "a link, which APM never follows" in audit.stdout + audit.stderr, args


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a mode-000 file"
)
def test_an_unreadable_personal_file_is_named_and_judged_never_aborts(tmp_path: Path) -> None:
    """QL (#6628 FWKOu): a receipt-recorded personal file APM cannot read is unverifiable:
    it is named, earns no personal exemption (so ``unmanaged_files: deny`` judges it like
    any file), and the other personal files keep theirs; never a traceback."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = _with_overlay(world)
    unreadable, *still_personal = sorted(load_receipt(bob.project))
    roots = sorted({path.split("/", 1)[0] for path in [unreadable, *still_personal]})
    policy = _deny_policy(bob, roots)
    (bob.project / unreadable).chmod(0)
    try:
        audit = bob.apm("audit", "--ci", "-f", "json", "--policy", str(policy))
    finally:
        (bob.project / unreadable).chmod(0o644)

    args = _args(bob, audit)
    output = audit.stdout + audit.stderr
    assert "Traceback" not in output and "Error:" not in output, args
    assert audit.returncode == 1, args
    assert _failed_checks(audit) == ["unmanaged-files"], args  # judged, never aborted
    assert unreadable in output, args
    assert not [path for path in still_personal if path in audit.stdout], args
