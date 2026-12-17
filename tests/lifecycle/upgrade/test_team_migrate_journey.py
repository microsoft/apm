"""J-MIGRATE: a team project installed by the latest release upgrades seamlessly (Refs #5955).

Release-proof journey T13 of the team model (epic #6609): "Upgrading is
seamless: current users are asked nothing, the lockfile stays byte-identical,
and at most one information line is printed once per clone."

Alice (Claude Code) set the project up with the LATEST released APM (the newest
wheel pinned in the upgrade lane's ``producers.json``) and committed it. She and
Ben then run this branch's build (the driver's entry point). Nothing the team
committed changes, ``git status`` stays clean, no command waits on a prompt
(stdin is a terminal nobody types into), and against the release's own
converged output the first install adds at most one information line (an
``[i]`` about the team set; no new ``[!]``/``[x]``) and the next adds none;
``[+]`` lines may change only to the install transcript's documented forms. Ben clones with Cursor already open in his
clone (an untracked ``.cursor/``): Cursor gets the team's skills, and neither the
lockfile nor ``git status`` sees it. A harness Ben installs later (Gemini) is
named in exactly one hint and deployed only after ``apm targets add gemini
--local`` (amendment 2 of #5955's record).

The negative control deletes the lock-recorded harness's folder in Ben's clone:
the lockfile alone keeps Claude in the team set, so an untracked folder is the
only thing that makes a harness Ben's.
"""

from __future__ import annotations

import os
import re
import shutil
from collections import Counter
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.team_world import LOCKFILE, TeamWorld, harness_home_dir
from tests.lifecycle.upgrade import producers
from tests.lifecycle.upgrade.lane import producer_engine

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-team.upgrade_is_seamless", "P-INV-I2", "P-INV-I5"),
]

# The latest release; re-pinning producers.json (0.42.0, ...) moves it forward.
PRODUCER = max(producers.pins(), key=producers.version_key)
TEAM = "claude"
SKILLS = ("review", "ship")
AGENT = "triage"  # a package with an agent: a harness's own folder shows its deployment
LATER = "gemini"  # a harness Ben installs after his first install
# A prompt on a pseudo-terminal blocks until the driver's timeout; Windows has no pty.
PTY = os.name != "nt"
_DURATION = re.compile(r"\d+(\.\d+)?\s*(ms|s)\b")
# The one information line T13 allows: it names the team set or its targets.
_TEAM_SET = re.compile(r"^\[i\].*\b(team|targets?)\b", re.IGNORECASE)
# T13 counts information lines (QL ruling): an upgrade adds at most one [i] and no [!]/[x].
_INFORMATION = ("[i]", "[!]", "[x]")
_SELECTION = "[i] Targets:"
# [+] lines may change form, but only to the install transcript's documented forms
# (S7, #6637: install/summary.py and up_to_date_line); durations read as <t>.
_SUMMARY_FORMS = (
    re.compile(r"\[\+\] \d+ packages? from apm\.lock\.yaml \(lockfile unchanged\)"),
    re.compile(
        r"\[\+\] Up to date(: \d+ packages?)?"
        r"( -> [\w-]+ \((team|yours)\)(, [\w-]+ \((team|yours)\))*)?(\s+<t>)?"
    ),
)


def _skill_dir(harness: str) -> str:
    skills = KNOWN_TARGETS[harness].primitives["skills"]
    return f"{skills.deploy_root or KNOWN_TARGETS[harness].root_dir}/{skills.subdir}"


def _lines(stdout: str) -> list[str]:
    return [_DURATION.sub("<t>", line.strip()) for line in stdout.splitlines() if line.strip()]


def _added(stdout: str, baseline: list[str]) -> list[str]:
    """Output lines beyond the release's own converged install, counted by occurrence:
    a line the release prints once and this build prints twice adds one."""
    unmatched = Counter(baseline)
    added = []
    for line in _lines(stdout):
        if unmatched[line]:
            unmatched[line] -= 1
        else:
            added.append(line)
    return added


def _information(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(_INFORMATION)]


def _converged_information(stdout: str, baseline: list[str]) -> list[str]:
    """Information a converged install adds beyond the release's, or the reason it fails.

    QL rule (e) on #6614: the run prints EXACTLY ONE ``[i] Targets:`` line, the run's
    one selection line (harness_overlay.selection_line). Its text may differ from the
    release's (a personal harness names its source), which is a replacement, not an
    addition; every other added information line still counts.
    """
    selection = [line for line in _lines(stdout) if line.startswith(_SELECTION)]
    if len(selection) != 1:
        return [f"expected exactly one {_SELECTION!r} line, got {selection}"]
    return [line for line in _information(_added(stdout, baseline)) if line != selection[0]]


def _undocumented_summary(lines: list[str]) -> list[str]:
    """Added [+] lines that are not one of the transcript's documented forms."""
    plus = [line for line in lines if line.startswith("[+]")]
    return [line for line in plus if not any(form.fullmatch(line) for form in _SUMMARY_FORMS)]


def _released_team_project(world: TeamWorld):
    """Alice's project as the latest release installed it, committed, and that
    release's own converged-install output (the baseline for new lines)."""
    alice = world.dev("alice", harness=TEAM)
    alice.write(".gitignore", "apm_modules/\n")
    (alice.project / KNOWN_TARGETS[TEAM].root_dir).mkdir()
    deps = "".join(f"    - path: ./packages/{name}\n" for name in (*SKILLS, AGENT))
    alice.write("apm.yml", f"name: web\nversion: 1.0.0\ndependencies:\n  apm:\n{deps}")
    for name in SKILLS:
        alice.write(
            f"packages/{name}/SKILL.md",
            f"---\nname: {name}\ndescription: {name} the change\n---\n{name.title()} it.\n",
        )
    alice.write(f"packages/{AGENT}/apm.yml", f"name: {AGENT}\nversion: 1.0.0\n")
    alice.write(
        f"packages/{AGENT}/.apm/agents/{AGENT}.agent.md",
        f"---\nname: {AGENT}\ndescription: Triage incoming issues\n---\nTriage the issue.\n",
    )
    release = producer_engine(PRODUCER).command
    released = driver.run(alice, ["install"], entry_point=release)
    assert released.returncode == 0, (PRODUCER, released.stdout, released.stderr)
    alice.commit_push(f"team setup with apm {PRODUCER}")
    converged = driver.run(alice, ["install"], entry_point=release)
    assert converged.returncode == 0, (PRODUCER, converged.stdout, converged.stderr)
    assert alice.status() == [], (PRODUCER, alice.status())
    return alice, _lines(converged.stdout)


def _committed(dev) -> dict[str, bytes]:
    return {
        path: (dev.project / path).read_bytes() for path in dev.git("ls-files").stdout.splitlines()
    }


def test_j_migrate_a_released_team_project_upgrades_seamlessly(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    alice, baseline = _released_team_project(world)
    team = _committed(alice)
    deployed = [f"{_skill_dir(TEAM)}/{name}/SKILL.md" for name in SKILLS]
    assert {"apm.yml", LOCKFILE, *deployed} <= set(team), sorted(team)

    first = driver.run(alice, ["install"], terminal_stdin=PTY)
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert _committed(alice) == team, "alice's upgrade rewrote committed bytes"
    added = _added(first.stdout, baseline)
    info = _information(added)
    assert len(info) <= 1 and all(map(_TEAM_SET.match, info)), (
        f"alice: the first install after the upgrade added lines beyond one [i] "
        f"team-set line: {info}"
    )
    assert _undocumented_summary(added) == [], f"alice: {_undocumented_summary(added)}"
    assert alice.status() == [], f"alice's upgrade left git status dirty: {alice.status()}"

    again = driver.run(alice, ["install"], terminal_stdin=PTY)
    assert again.returncode == 0, (again.stdout, again.stderr)
    added = _added(again.stdout, baseline)
    repeated = _converged_information(again.stdout, baseline)
    assert repeated == [], f"alice's second install repeated information: {repeated}"
    assert _undocumented_summary(added) == [], f"alice: {_undocumented_summary(added)}"
    assert _committed(alice) == team
    assert alice.status() == [], alice.status()

    # Ben clones with Cursor already open in it (an untracked .cursor/): it is his harness.
    ben = world.dev("ben")
    (ben.project / KNOWN_TARGETS["cursor"].root_dir).mkdir()
    joined = driver.run(ben, ["install"], terminal_stdin=PTY)
    errors = [line for line in joined.stderr.splitlines() if line.startswith("Error:")]
    assert joined.returncode == 0, (
        f"ben's install with an untracked .cursor/ exited {joined.returncode}: {errors}"
    )
    for name in SKILLS:
        received = ben.project / _skill_dir("cursor") / name / "SKILL.md"
        assert received.read_bytes() == team[f"packages/{name}/SKILL.md"], received
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE], "cursor entered the lock"
    assert _committed(ben) == team, "ben's personal harness rewrote committed bytes"
    assert ben.status() == [], f"ben's personal harness shows in git status: {ben.status()}"

    settled = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert settled.returncode == 0, (settled.stdout, settled.stderr)
    added = _added(settled.stdout, baseline)
    repeated = _converged_information(settled.stdout, baseline)
    assert repeated == [], f"ben's converged install repeated information: {repeated}"
    assert _undocumented_summary(added) == [], f"ben: {_undocumented_summary(added)}"
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE]
    assert ben.status() == [], ben.status()

    # Amendment 2: a harness installed later is named once and never deployed silently.
    later_root = ben.project / KNOWN_TARGETS[LATER].root_dir
    (ben.home / harness_home_dir(LATER)).mkdir(parents=True)
    found = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert found.returncode == 0, (found.stdout, found.stderr)
    hints = [line for line in _lines(found.stdout) if LATER in line]
    assert len(hints) == 1 and f"apm targets add {LATER} --local" in hints[0], hints
    assert not later_root.exists(), f"{LATER} was deployed without being added"
    quiet = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert quiet.returncode == 0, (quiet.stdout, quiet.stderr)
    assert [line for line in _lines(quiet.stdout) if LATER in line] == [], quiet.stdout
    assert not later_root.exists(), f"{LATER} was deployed without being added"

    # The printed hint: $ apm targets add gemini --local, then install deploys it for Ben only.
    chosen = driver.run(ben, ["targets", "add", LATER, "--local"], terminal_stdin=PTY)
    assert chosen.returncode == 0, (chosen.stdout, chosen.stderr)
    assert _committed(ben) == team, "a --local choice changed a committed file"
    deployed = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert deployed.returncode == 0, (deployed.stdout, deployed.stderr)
    assert [p for p in later_root.rglob("*") if p.is_file()], f"{LATER} got nothing after add"
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE], f"{LATER} entered the lock"
    assert ben.status() == [], f"ben's {LATER} shows in git status: {ben.status()}"


def test_j_migrate_control_the_lock_keeps_a_deleted_harness_folder_team(tmp_path: Path) -> None:
    """Negative control: with its folder gone, the lock-recorded harness is still the team's."""
    world = TeamWorld(tmp_path)
    alice, _ = _released_team_project(world)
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


_RELEASED = ["[i] Targets: claude  (source: apm.yml)", "[+] Up to date: 3 packages"]
_PERSONAL = "[i] Targets: claude, cursor  (source: claude from apm.lock.yaml (team); cursor yours)"


@pytest.mark.parametrize(
    ("stdout", "violations"),
    [
        ("\n".join([_PERSONAL, _RELEASED[1]]), 0),
        ("\n".join([_PERSONAL, "[i] Something new", _RELEASED[1]]), 1),
        ("\n".join([_PERSONAL, _RELEASED[0], _RELEASED[1]]), 1),
        (_RELEASED[1], 1),
    ],
    ids=["one-replaced-selection-line", "another-added-line", "two-targets-lines", "no-targets"],
)
def test_j_migrate_control_the_converged_oracle_allows_only_the_one_selection_line(
    stdout: str, violations: int
) -> None:
    """Negative control (QL rule (e) on #6614): only the run's one Targets line may change."""
    assert len(_converged_information(stdout, _RELEASED)) == violations
