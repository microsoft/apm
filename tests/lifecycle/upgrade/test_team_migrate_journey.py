"""J-MIGRATE: a team project installed by the released APM upgrades seamlessly (Refs #5955).

Release-proof journey T13 of the team model (epic #6609): "Upgrading is
seamless: current users are asked nothing, the lockfile stays byte-identical,
and at most one information line is printed once per clone."

Alice (Claude Code) set the project up with the previous release (the upgrade
lane's pinned N-1 wheel, ``producers.json``) and committed it. She and Ben then
run the candidate. Nothing the team committed changes, ``git status`` stays
clean, no command waits on a prompt (stdin is a terminal nobody types into),
the first install prints at most one ``[i]`` line and the next prints none.
Then Ben opens Cursor in his clone (an untracked ``.cursor/``): Cursor gets the
team's skills, and neither the lockfile nor ``git status`` sees it.

The negative control deletes the lock-recorded harness's folder in Ben's clone:
the lockfile alone keeps Claude in the team set, so an untracked folder is the
only thing that makes a harness Ben's.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import LOCKFILE, TeamWorld
from tests.lifecycle.upgrade import producers
from tests.lifecycle.upgrade.lane import producer_engine

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-team.upgrade_is_seamless", "P-INV-I2", "P-INV-I5"),
]

# Today every install prints the target line, a no-change line and, on main
# (#6355), a .gitattributes marking line: three [i] lines where T13 allows one.
_SEAMLESS = KnownFailure(
    "#5955",
    "the first install after an upgrade prints several information lines",
    r"alice: the first install after the upgrade printed \d+ \[i\] lines \(at most 1\)",
    kind="deferred-design",
)
PRODUCER = producers.previous_release(producers.candidate_version())
TEAM = "claude"
SKILLS = ("review", "ship")
# A prompt on a pseudo-terminal blocks until the driver's timeout; Windows has no pty.
PTY = os.name != "nt"


def _skill_dir(harness: str) -> str:
    skills = KNOWN_TARGETS[harness].primitives["skills"]
    return f"{skills.deploy_root or KNOWN_TARGETS[harness].root_dir}/{skills.subdir}"


def _info(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines() if line.strip().startswith("[i]")]


def _released_team_project(world: TeamWorld):
    """Alice's project as the previous release installed and she committed it."""
    alice = world.dev("alice", harness=TEAM)
    alice.write(".gitignore", "apm_modules/\n")
    (alice.project / KNOWN_TARGETS[TEAM].root_dir).mkdir()
    deps = "".join(f"    - path: ./packages/{name}\n" for name in SKILLS)
    alice.write("apm.yml", f"name: web\nversion: 1.0.0\ndependencies:\n  apm:\n{deps}")
    for name in SKILLS:
        alice.write(
            f"packages/{name}/SKILL.md",
            f"---\nname: {name}\ndescription: {name} the change\n---\n{name.title()} it.\n",
        )
    released = driver.run(alice, ["install"], entry_point=producer_engine(PRODUCER).command)
    assert released.returncode == 0, (PRODUCER, released.stdout, released.stderr)
    alice.commit_push(f"team setup with apm {PRODUCER}")
    return alice


def _committed(dev) -> dict[str, bytes]:
    return {
        path: (dev.project / path).read_bytes() for path in dev.git("ls-files").stdout.splitlines()
    }


@_SEAMLESS.mark()
def test_j_migrate_a_released_team_project_upgrades_seamlessly(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    alice = _released_team_project(world)
    team = _committed(alice)
    deployed = [f"{_skill_dir(TEAM)}/{name}/SKILL.md" for name in SKILLS]
    assert {"apm.yml", LOCKFILE, *deployed} <= set(team), sorted(team)

    first = driver.run(alice, ["install"], terminal_stdin=PTY)
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert _committed(alice) == team, "alice's upgrade rewrote committed bytes"
    info = _info(first.stdout)
    assert len(info) <= 1, (
        f"alice: the first install after the upgrade printed {len(info)} [i] lines "
        f"(at most 1): {info}"
    )
    assert alice.status() == [], f"alice's upgrade left git status dirty: {alice.status()}"

    again = driver.run(alice, ["install"], terminal_stdin=PTY)
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _info(again.stdout) == [], f"alice's second install printed: {_info(again.stdout)}"
    assert _committed(alice) == team
    assert alice.status() == [], alice.status()

    ben = world.dev("ben")
    joined = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert joined.returncode == 0, (joined.stdout, joined.stderr)
    assert len(_info(joined.stdout)) <= 1, f"ben's first install printed {_info(joined.stdout)}"
    assert _committed(ben) == team, "ben's install rewrote committed bytes"
    assert ben.status() == [], f"ben's install left git status dirty: {ben.status()}"

    # Ben opens Cursor in his clone: an untracked harness folder is his, not the team's.
    (ben.project / KNOWN_TARGETS["cursor"].root_dir).mkdir()
    personal = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert personal.returncode == 0, (personal.stdout, personal.stderr)
    for name in SKILLS:
        received = ben.project / _skill_dir("cursor") / name / "SKILL.md"
        assert received.read_text(encoding="utf-8") == team[f"packages/{name}/SKILL.md"].decode()
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE], "cursor entered the lock"
    assert _committed(ben) == team, "ben's personal harness rewrote committed bytes"
    assert ben.status() == [], f"ben's personal harness shows in git status: {ben.status()}"

    settled = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert settled.returncode == 0, (settled.stdout, settled.stderr)
    assert _info(settled.stdout) == [], f"ben's converged install printed {_info(settled.stdout)}"
    assert ben.status() == [], ben.status()


def test_j_migrate_control_the_lock_keeps_a_deleted_harness_folder_team(tmp_path: Path) -> None:
    """Negative control: with its folder gone, the lock-recorded harness is still the team's."""
    world = TeamWorld(tmp_path)
    alice = _released_team_project(world)
    team = _committed(alice)
    ben = world.dev("ben")
    shutil.rmtree(ben.project / KNOWN_TARGETS[TEAM].root_dir)

    result = driver.run(ben, ["install"], terminal_stdin=PTY)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE]
    assert _committed(ben) == team, "the team harness was not restored byte for byte"
    tracked = [line for line in ben.status() if not line.startswith("??")]
    assert tracked == [], f"ben's install left team files changed: {tracked}"
    assert not (ben.project / KNOWN_TARGETS["cursor"].root_dir).exists()
