"""J-BEN: the second developer's first run on a Claude team, as printed (Refs #5955).

Release-proof journey of the team model (epic #6609). Ben runs Cursor; the
team's ``apm.yml`` declares ``targets: [claude]`` and commits a hand-written
``.cursor/mcp.json``. The epic's transcript, run literally (timings vary)::

    $ git clone git@github.com:acme/web.git && cd web
    $ apm install
    [i] Targets: claude (team, apm.yml) + cursor (yours, detected: Cursor session)
    [+] 6 packages from apm.lock.yaml (lockfile unchanged)
        claude  committed by team, up to date
        cursor  6 skills, 2 rules -> .cursor/  personal, not committed
    [!] .cursor/mcp.json is committed by the team; 1 MCP server not added for you
        Fix: ask the team to add cursor (apm targets add cursor), or use Cursor's user MCP settings
    [i] Personal files are ignored only in this clone (.git/info/exclude)
    Done in 0.9s
    $ git status --short
    $                                  # nothing: lock, apm.yml, .gitignore untouched
    $ apm install
    [+] Up to date: 6 packages -> claude (team), cursor (yours)  0.1s

Each printed line is asserted for its text and for the state it claims. The
negative control is a teammate whose harness is the team's: he gets no
personal files and no exclude block.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import LOCKFILE, Dev, TeamWorld

pytestmark = [
    pytest.mark.promise(
        "P-LAW-team.first_run_names_each_target", "P-INV-I5", "P-INV-I6", "P-INV-I9"
    )
]

# Today the selection line names only the team's claude: nothing deploys for
# Ben's Cursor and the line has no team/yours split.
_FIRST_RUN = KnownFailure(
    "#5955",
    "a teammate's first install names and deploys only the team harness",
    r"ben's first install: no line names claude \(team, apm\.yml\) \+ cursor "
    r"\(yours, detected: Cursor session\)",
    kind="deferred-design",
)
TEAM = "claude"
SKILL_PACKAGES = ("review", "ship", "test", "docs")
RULE_PACKAGES = ("triage", "release")
PACKAGES = (*SKILL_PACKAGES, *RULE_PACKAGES)
# What Cursor's integrated terminal and agent shell export: Ben runs apm inside Cursor.
CURSOR_SESSION = {"CURSOR_TRACE_ID": "ben-cursor-session", "CURSOR_AGENT": "1"}
TEAM_MCP_JSON = '{\n  "mcpServers": {}\n}\n'
PTY = os.name != "nt"
_EXCLUDE = ".git/info/exclude"
# The first-run transcript: (line pattern, the meaning the test checks below).
FIRST_RUN = (
    (
        r"\[i\] Targets: claude \(team, apm\.yml\) \+ cursor \(yours, detected: Cursor session\)",
        "claude (team, apm.yml) + cursor (yours, detected: Cursor session)",
    ),
    (r"\[\+\] 6 packages from apm\.lock\.yaml \(lockfile unchanged\)", "6 locked packages"),
    (r"claude\s+committed by team, up to date", "claude is the team's, unchanged"),
    (
        r"cursor\s+6 skills, 2 rules -> \.cursor/\s+personal, not committed",
        "cursor got 6 skills and 2 rules, personal",
    ),
    (
        r"\[!\] \.cursor/mcp\.json is committed by the team; 1 MCP server not added for you",
        "the team's .cursor/mcp.json is withheld",
    ),
    (
        r"Fix: ask the team to add cursor \(apm targets add cursor\), "
        r"or use Cursor's user MCP settings",
        "the fix for the withheld MCP server",
    ),
    (
        r"\[i\] Personal files are ignored only in this clone \(\.git/info/exclude\)",
        "personal files are excluded in this clone",
    ),
    (r"Done in \d+(\.\d+)?s", "done"),
)
CONVERGED = r"\[\+\] Up to date: 6 packages -> claude \(team\), cursor \(yours\)\s+\d+(\.\d+)?s"


def _primitive_dir(harness: str, primitive: str) -> str:
    target = KNOWN_TARGETS[harness]
    spec = target.primitives[primitive]
    return f"{spec.deploy_root or target.root_dir}/{spec.subdir}"


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name} the change\n---\n{name.title()} it.\n"


def _claude_team(world: TeamWorld) -> Dev:
    """Alice's Claude team project ``acme/web``: 6 packages, 2 with a rule, 1 MCP server."""
    alice = world.dev("alice", harness=TEAM)
    alice.write(".gitignore", "apm_modules/\n")
    for name in SKILL_PACKAGES:
        alice.write(f"packages/{name}/SKILL.md", _skill(name))
    for name in RULE_PACKAGES:
        alice.write(f"packages/{name}/apm.yml", f"name: {name}\nversion: 1.0.0\n")
        alice.write(f"packages/{name}/.apm/skills/{name}/SKILL.md", _skill(name))
        alice.write(
            f"packages/{name}/.apm/instructions/{name}.instructions.md",
            f"---\napplyTo: '**'\ndescription: {name} rule\n---\nAlways {name}.\n",
        )
    deps = "".join(f"    - path: ./packages/{name}\n" for name in PACKAGES)
    alice.write(
        "apm.yml",
        f"name: web\nversion: 1.0.0\ntargets:\n  - {TEAM}\ndependencies:\n  apm:\n{deps}"
        "  mcp:\n    - name: lint\n      registry: false\n      transport: stdio\n"
        "      command: npx\n      args:\n        - -y\n        - '@acme/lint-mcp'\n",
    )
    alice.write(".cursor/mcp.json", TEAM_MCP_JSON)
    alice.write("AGENTS.md", "# acme/web\n")
    setup = alice.apm("install")
    assert setup.returncode == 0, (setup.stdout, setup.stderr)
    alice.commit_push("acme/web: claude team")
    return alice


def _committed(dev: Dev) -> dict[str, bytes]:
    return {
        path: (dev.project / path).read_bytes() for path in dev.git("ls-files").stdout.splitlines()
    }


def _lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines() if line.strip()]


@_FIRST_RUN.mark()
def test_j_ben_first_run_on_a_claude_team_reads_as_printed(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _claude_team(world)

    # $ git clone git@github.com:acme/web.git && cd web
    ben = world.dev("ben", harness="cursor")
    ben.env.update(CURSOR_SESSION)
    team = _committed(ben)
    assert ben.status() == [], ben.status()
    cloned = ben.snapshot()

    # $ apm install
    first = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert first.returncode == 0, (first.stdout, first.stderr)
    lines = _lines(first.stdout)
    found = []
    for pattern, meaning in FIRST_RUN:
        hits = [i for i, line in enumerate(lines) if re.fullmatch(pattern, line)]
        assert hits, f"ben's first install: no line names {meaning}; it printed {lines}"
        found.append(hits[0])
    assert found == sorted(found), (
        f"ben's first install prints the transcript out of order: {lines}"
    )
    assert len(lines) == len(FIRST_RUN), f"ben's first install printed extra lines: {lines}"
    assert first.stderr == "", first.stderr

    # Line 2: the lockfile is unchanged. Line 3: claude's committed files are untouched.
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE]
    assert _committed(ben) == team, "ben's install rewrote a committed file"
    # Line 4: cursor received 6 skills and 2 rules, none of them committed.
    personal = [f"{_primitive_dir('cursor', 'skills')}/{name}/SKILL.md" for name in PACKAGES]
    personal += [f"{_primitive_dir('cursor', 'instructions')}/{n}.mdc" for n in RULE_PACKAGES]
    for path in personal:
        assert (ben.project / path).is_file(), f"cursor has no {path}"
        assert path not in team, f"{path} is committed"
    # Line 5: the team's .cursor/mcp.json keeps the team's bytes; the server is not added.
    assert (ben.project / ".cursor/mcp.json").read_text(encoding="utf-8") == TEAM_MCP_JSON
    # Line 7: the personal files are ignored through this clone's exclude file only.
    exclude = (ben.project / _EXCLUDE).read_text(encoding="utf-8")
    for path in personal:
        ignored = ben.git("check-ignore", "--no-index", "--verbose", path, check=False)
        assert ignored.returncode == 0, f"{path} is not ignored"
        assert ignored.stdout.startswith(_EXCLUDE + ":"), f"{path}: {ignored.stdout!r}"
        assert {path, f"/{path}"} & set(exclude.splitlines()), f"{path} is not listed exactly"
    assert (ben.project / ".gitignore").read_bytes() == team[".gitignore"]
    oracles.shared_files_untouched(cloned, ben.snapshot(), who="ben", args=first.stdout[-800:])

    # $ git status --short   -> nothing: lock, apm.yml, .gitignore untouched
    status = ben.git("status", "--short", "--untracked-files=all")
    assert status.stdout == "", f"ben's git status after the first install: {status.stdout!r}"

    # $ apm install
    again = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert len(_lines(again.stdout)) == 1, f"ben's second install: {_lines(again.stdout)}"
    assert re.fullmatch(CONVERGED, _lines(again.stdout)[0]), _lines(again.stdout)
    assert _committed(ben) == team
    assert ben.git("status", "--short", "--untracked-files=all").stdout == ""
    assert (ben.project / _EXCLUDE).read_text(encoding="utf-8") == exclude


def test_j_ben_control_a_teammate_on_the_team_harness_has_nothing_personal(
    tmp_path: Path,
) -> None:
    """Negative control: Carol runs the team's own harness, so nothing is hers to exclude."""
    world = TeamWorld(tmp_path)
    _claude_team(world)
    carol = world.dev("carol", harness=TEAM)
    team = _committed(carol)

    result = driver.run(carol, ["install"], terminal_stdin=PTY)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "yours" not in result.stdout, result.stdout
    assert "Personal files" not in result.stdout, result.stdout
    assert _committed(carol) == team
    assert not (carol.project / _EXCLUDE).exists()
    assert not (carol.project / _primitive_dir("cursor", "instructions")).exists()
    assert carol.git("status", "--short", "--untracked-files=all").stdout == ""
