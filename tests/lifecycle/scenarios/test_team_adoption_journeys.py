"""Team adoption journeys T1-T5, T8 and T10 through the real CLI (Refs #5955).

T3 (several harnesses never cause an ambiguity error) ships and holds; the
others stay strict known failures until their slices land.

Developers on different harnesses share one remote through the team world
(tests/lifecycle/team_world.py): Ana sets the team project up and pushes it, a
teammate clones it and runs ``apm``. Main breaks each promise today, so each
cell is a strict known failure whose signature is the promise's own break on
main; it turns loud (XPASS) when the team model ships.
T2 holds since the personal harness overlay (#6608) and is a plain cell.

Every cell asserts the teammate's own outcome first (an exit code, the files
their harness reads), so a cell never passes or fails because nothing ran.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-TEAM-T1", "P-TEAM-T2", "P-TEAM-T3", "P-TEAM-T4", "P-TEAM-T5", "P-TEAM-T8", "P-TEAM-T10"
    ),
]


def _breaks(promise: str, match: str) -> pytest.MarkDecorator:
    """A strict known failure on main for team-adoption *promise*, pinned to *match*."""
    known = KnownFailure(
        "#5955",
        f"team-adoption {promise}: breaks on main until the team model ships",
        match,
        kind="deferred-design",
    )
    return known.mark()


_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_MARKERS = {"claude": ("CLAUDE.md", "# Team\n"), "cursor": (".cursorrules", "Be brief.\n")}


def _team_project(world: TeamWorld, harness: str = "claude") -> Dev:
    """Ana sets up the shared project in her harness and pushes it with its lockfile."""
    ana = world.dev("ana", harness=harness)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(*_MARKERS[harness])
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _installed(dev: Dev, *args: str) -> tuple:
    """Run ``apm *args`` as *dev*, assert it succeeded, and return oracle evidence."""
    result = dev.apm(*args)
    evidence = (dev.name, args, result.returncode, result.stdout[-1500:])
    assert result.returncode == 0, evidence
    return evidence


def _recorded_targets(lock: bytes | None) -> set[str]:
    rows = (yaml.safe_load(lock or b"") or {}).get("deployments") or []
    return {row["target"] for row in rows if isinstance(row, dict) and "target" in row}


def _with_personal_target(world: TeamWorld, name: str, harness: str) -> tuple[Dev, tuple]:
    """A teammate points APM at their own harness, as APM tells users to today."""
    dev = world.dev(name, harness=harness)
    _installed(dev, "config", "set", "target", harness)
    evidence = _installed(dev, "install")
    oracles.harness_receives(dev, harness, ["review"], args=evidence)
    return dev, evidence


def test_t1_a_one_off_target_install_never_rewrites_the_team_lockfile(tmp_path: Path) -> None:
    """T1: your install never rewrites the team lockfile; only a change to team intent does."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    ben = world.dev("ben", harness="cursor")
    team_lock = world.lock_bytes(ben)

    evidence = _installed(ben, "install", "--target", "cursor")

    assert (ben.project / "apm.lock.yaml").exists(), evidence
    oracles.harness_receives(ben, "cursor", ["review"], args=evidence)
    oracles.team_lock_stable(team_lock, world.lock_bytes(ben), who="ben", args=evidence)


def test_t2_a_fresh_clone_deploys_into_your_own_harness(tmp_path: Path) -> None:
    """T2: on a fresh clone, `apm install` deploys the team's packages into your harness."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    shared = {path: digest for path, digest in bob.snapshot().items() if path != "apm.lock.yaml"}

    evidence = _installed(bob, "install")

    assert (bob.project / "apm.lock.yaml").exists(), evidence
    oracles.harness_receives(bob, "cursor", ["review"], args=evidence)
    after = bob.snapshot()
    assert {path: after.get(path) for path in shared} == shared, evidence


def test_t3_several_harnesses_never_cause_an_ambiguity_error(tmp_path: Path) -> None:
    """T3: a clone holding several harnesses' folders installs to each, never stops."""
    world = TeamWorld(tmp_path)
    _team_project(world)
    chen = world.dev("chen", harness=("claude", "cursor", "copilot"))
    chen.write(".cursorrules", "Be brief.\n")
    chen.write(".github/copilot-instructions.md", "# Chen\n")

    result = chen.apm("install")

    output = result.stdout + result.stderr
    assert result.returncode == 0, f"T3: install stopped: {output}"
    for harness in ("claude", "cursor", "copilot"):
        oracles.harness_receives(chen, harness, ["review"], args=(output[-1500:],))


def test_t3_an_untracked_root_harness_stays_out_of_the_team_lock(tmp_path: Path) -> None:
    """T3 under the team record: the union deploys to an untracked .cursor/, but with a
    committed lock that folder is personal and never recorded in apm.lock.yaml."""
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    team = _recorded_targets(world.lock_bytes(ana))
    ben = world.dev("ben", harness="cursor")
    (ben.project / ".cursor").mkdir()

    _installed(ben, "install")

    assert ".cursor" not in ben.git("ls-files").stdout
    mine = _recorded_targets(world.lock_bytes(ben))
    assert "cursor" not in mine, (
        f"T3: an untracked root harness entered the team lock {sorted(team)} -> {sorted(mine)}"
    )


# QL (#6607 fold, ruling B): #6607 composes only after #6616's inferred team set.
def test_t3_an_untracked_cursor_folder_is_personal_under_a_committed_lock(
    tmp_path: Path,
) -> None:
    """No targets:, a committed lock with claude rows; Bob (no home harness) clones,
    adds an untracked .cursor/ and runs plain `apm install`: exit 0, claude stays the
    team, cursor deploys as personal, and the lock is byte-equal (never an ambiguity
    refusal, never a team write)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(*_MARKERS["claude"])
    ana.commit_push("the team's claude marker is tracked")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    _installed(ana, "install")
    ana.commit_push("team setup")
    team = _recorded_targets(world.lock_bytes(ana))
    assert team == {"claude"}, team
    bob = world.dev("bob")
    before = world.lock_bytes(bob)
    attributes = bob.project / ".gitattributes"
    marked = attributes.read_bytes() if attributes.is_file() else None
    (bob.project / ".cursor").mkdir()

    evidence = _installed(bob, "install")

    assert world.lock_bytes(bob) == before, (
        f"T3: bob's untracked .cursor/ changed the team lock {sorted(team)} -> "
        f"{sorted(_recorded_targets(world.lock_bytes(bob)))}",
        evidence,
    )
    after = attributes.read_bytes() if attributes.is_file() else None
    assert after == marked, ("T3: bob's untracked .cursor/ changed .gitattributes", evidence)
    output = evidence[3]
    assert re.search(r"Targets: claude, cursor\s+\(source: claude from .*; cursor yours", output), (
        evidence
    )
    assert "personal file" in output, evidence
    assert ".cursor" not in bob.git("ls-files").stdout, evidence


def test_t3_two_tracked_harnesses_and_one_untracked_lock_only_the_tracked(
    tmp_path: Path,
) -> None:
    """QL control (#6607 rule (e), INT's B rule): with no lock, tracked root harness
    folders deploy as team and an untracked one as personal, so a first install records
    only the two tracked harnesses (no untracked folder ever becomes team, the T8 leak)."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(*_MARKERS["claude"])
    ana.write(".kiro/steering/team.md", "Kiro team steering.\n")
    ana.commit_push("the team's claude and kiro markers are tracked")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    (ana.project / ".cursor").mkdir()  # untracked

    evidence = _installed(ana, "install")

    assert _recorded_targets(world.lock_bytes(ana)) == {"claude", "kiro"}, evidence
    assert "cursor stays yours" in evidence[3], evidence
    assert "Targets: claude, kiro" in evidence[3], evidence  # never auto-detect's union


@_breaks("T4", r"T4: recorded team targets moved")
def test_t4_a_personal_harness_never_enters_the_team_harness_set(tmp_path: Path) -> None:
    """T4: with targets: absent the team set is the committed lock's harnesses plus
    git-tracked root folders; a personal harness never enters the lock."""
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    team = _recorded_targets(world.lock_bytes(ana))

    ben, _ = _with_personal_target(world, "ben", "cursor")

    mine = _recorded_targets(world.lock_bytes(ben))
    assert mine == team, f"T4: recorded team targets moved {sorted(team)} -> {sorted(mine)}"
    assert (ben.project / "apm.yml").read_bytes() == (ana.project / "apm.yml").read_bytes()


def test_t5_personal_harness_files_are_kept_out_of_git_staging(tmp_path: Path) -> None:
    """T5: a personal harness's files are not stageable by an ordinary `git add -A`."""
    world = TeamWorld(tmp_path)
    _team_project(world, harness="cursor")
    ben = world.dev("ben", harness="claude")

    evidence = _installed(ben, "install", "--target", "claude")

    oracles.harness_receives(ben, "claude", ["review"], args=evidence)
    oracles.no_personal_files(ben, ["claude"], team=["cursor"], args=evidence)
    personal = ".claude/skills/review/SKILL.md"
    ignored = ben.git("check-ignore", "--quiet", personal, check=False)
    assert (ben.project / personal).is_file() and ignored.returncode == 0, ben.status()


@_breaks("T8", r"T8: personal config modified shared files")
def test_t8_personal_config_never_changes_shared_files(tmp_path: Path) -> None:
    """T8: personal settings never change shared files or the team's rendered files."""
    world = TeamWorld(tmp_path)
    _team_project(world)

    ben, _ = _with_personal_target(world, "ben", "cursor")

    porcelain = ben.git("status", "--porcelain", "--untracked-files=all").stdout
    changed = _shared_changes(porcelain)
    assert changed == [], f"T8: personal config modified shared files: {changed}"


def _shared_changes(porcelain: str) -> list[str]:
    """Every change to a tracked file: modified, deleted, renamed or type-changed.
    Only untracked outputs (``??``) can be personal."""
    return [line for line in porcelain.splitlines() if line.strip() and not line.startswith("??")]


def test_t8_oracle_flags_a_deleted_team_file(tmp_path: Path) -> None:
    """Negative control for T8: deleting Ana's committed skill is a shared change,
    while an untracked personal output is not."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.commit_push("team skill")
    ben = world.dev("ben", harness="cursor")
    (ben.project / "packages" / "review" / "SKILL.md").unlink()
    ben.write(".cursor/rules/mine.md", "personal\n")

    assert not (ben.project / "packages" / "review" / "SKILL.md").exists()
    porcelain = ben.git("status", "--porcelain", "--untracked-files=all").stdout
    assert _shared_changes(porcelain) == [" D packages/review/SKILL.md"]


@_breaks("T10", r"lockfiles differ across")
def test_t10_every_clone_reaches_the_same_team_state(tmp_path: Path) -> None:
    """T10: any developer's clone + install reaches the author's lockfile and team files."""
    world = TeamWorld(tmp_path)
    ana = _team_project(world)

    ben, evidence = _with_personal_target(world, "ben", "cursor")

    oracles.team_locks_agree([ana, ben], args=evidence)
    # Only tracked team files: ignored bookkeeping (.apm-local/installation) is per checkout.
    tracked = set(ana.git("ls-files").stdout.split())
    shared = {p: d for p, d in ana.snapshot().items() if p in tracked}
    assert shared, "T10: the author tracks no team files"
    assert {p: ben.snapshot().get(p) for p in shared} == shared, evidence
