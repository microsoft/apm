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

Each printed line is asserted for its text and for the state it claims; the
selection line in its canonical one-line form (#6608: ``Targets: claude, cursor
(source: claude from apm.yml; cursor yours, running inside, not in
apm.lock.yaml)``), the cursor row says ``yours, not committed`` (S7 ruling), and
it names the real destinations (``KNOWN_TARGETS``: skills in
``.agents/skills/``, rules in ``.cursor/rules/``). Then Ben runs the printed fix,
``apm targets add cursor``: cursor joins ``targets:`` with the manifest otherwise
byte-stable, the lock gains cursor's records and the personal ones are retired.

Negative controls: a teammate whose harness is the team's gets no personal
files and no exclude block (passes today); on a Copilot team, which reads
``.agents/skills/``, Ben's Cursor adds no personal file there (R1, strict until
the overlay lands).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import LOCKFILE, Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-team.first_run_names_each_target", "P-INV-I5", "P-INV-I6", "P-INV-I9"
    ),
]

# Today the selection line names only the team's claude: nothing deploys for
# Ben's Cursor and the line has no team/yours split.
_FIRST_RUN = KnownFailure(
    "#5955",
    "a teammate's first install names and deploys only the team harness",
    r"ben's first install: no line names claude from apm\.yml \+ cursor yours, "
    r"running inside, not in apm\.lock\.yaml",
    kind="deferred-design",
)
TEAM = "claude"
SKILL_PACKAGES = ("review", "ship", "test", "docs")
RULE_PACKAGES = ("triage", "release")
PACKAGES = (*SKILL_PACKAGES, *RULE_PACKAGES)
try:  # the overlay owner's session markers and source wording (#6608, S4)
    from apm_cli.install.harness_overlay import _SESSION_MARKERS, SOURCE_SESSION
except ImportError:  # until #6608 lands: what it reads and prints for a Cursor session
    _SESSION_MARKERS = {"cursor": ("CURSOR_TRACE_ID",)}
    SOURCE_SESSION = "running inside"
# Ben runs apm inside Cursor; a marker counts only with ~/.cursor installed (Dev harness).
CURSOR_SESSION = dict.fromkeys(_SESSION_MARKERS["cursor"], "ben-cursor-session")
TEAM_TARGET_LINE = "  - {team}  # the harness the team commits\n"
TEAM_MCP_JSON = '{\n  "mcpServers": {}\n}\n'
PTY = os.name != "nt"
_EXCLUDE = ".git/info/exclude"


def _primitive_dir(harness: str, primitive: str) -> str:
    target = KNOWN_TARGETS[harness]
    spec = target.primitives[primitive]
    return f"{spec.deploy_root or target.root_dir}/{spec.subdir}"


CURSOR_SKILLS = _primitive_dir("cursor", "skills")
CURSOR_RULES = _primitive_dir("cursor", "instructions")
# The first-run transcript: (line pattern, the meaning the test checks below).
FIRST_RUN = (
    (
        # The canonical selection line (#6608): team from apm.yml, cursor yours by session.
        r"\[i\] Targets: claude, cursor\s+\(source: claude from apm\.yml; cursor yours, "
        rf"{re.escape(SOURCE_SESSION)}, not in apm\.lock\.yaml\)",
        f"claude from apm.yml + cursor yours, {SOURCE_SESSION}, not in apm.lock.yaml",
    ),
    (r"\[\+\] 6 packages from apm\.lock\.yaml \(lockfile unchanged\)", "6 locked packages"),
    (r"claude\s+committed by team, up to date", "claude is the team's, unchanged"),
    (
        rf"cursor\s+6 skills, 2 rules -> {re.escape(CURSOR_SKILLS)}/, "
        rf"{re.escape(CURSOR_RULES)}/\s+yours, not committed",
        "cursor got 6 skills and 2 rules, yours",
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


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name} the change\n---\n{name.title()} it.\n"


def _team_project(world: TeamWorld, team: str = TEAM, *, cursor_mcp: bool = True) -> Dev:
    """Alice's team project ``acme/web``: 6 packages, 2 with a rule, 1 MCP server."""
    alice = world.dev("alice", harness=team)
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
        "# acme/web: the team's APM manifest\nname: web\nversion: 1.0.0\ntargets:\n"
        f"{TEAM_TARGET_LINE.format(team=team)}dependencies:\n  apm:\n{deps}"
        "  mcp:\n    - name: lint\n      registry: false\n      transport: stdio\n"
        "      command: npx\n      args:\n        - -y\n        - '@acme/lint-mcp'\n",
    )
    if cursor_mcp:
        alice.write(".cursor/mcp.json", TEAM_MCP_JSON)
    setup = alice.apm("install")
    assert setup.returncode == 0, (setup.stdout, setup.stderr)
    alice.commit_push(f"acme/web: {team} team")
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
    _team_project(world)

    # $ git clone git@github.com:acme/web.git && cd web
    ben = world.dev("ben", harness="cursor")
    ben.env.update(CURSOR_SESSION)
    team = _committed(ben)
    assert ben.status() == [], ben.status()
    cloned = ben.snapshot()
    personal = [f"{CURSOR_SKILLS}/{name}/SKILL.md" for name in PACKAGES]
    personal += [f"{CURSOR_RULES}/{name}.mdc" for name in RULE_PACKAGES]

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

    # Line 2: the lockfile is unchanged. Line 3: claude's files are git-tracked ("committed
    # by team") and untouched.
    claude_files = [f"{_primitive_dir(TEAM, 'skills')}/{name}/SKILL.md" for name in PACKAGES]
    assert set(claude_files) <= set(team), f"claude's outputs are not committed: {sorted(team)}"
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE]
    assert _committed(ben) == team, "ben's install rewrote a committed file"
    # Line 4: cursor received 6 skills and 2 rules, none of them committed.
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

    # The printed fix: $ apm targets add cursor  (then the install it asks for)
    manifest = team["apm.yml"].decode()
    promoted = driver.run(ben, ["targets", "add", "cursor"], terminal_stdin=PTY)
    assert promoted.returncode == 0, (promoted.stdout, promoted.stderr)
    team_line = TEAM_TARGET_LINE.format(team=TEAM)
    assert (ben.project / "apm.yml").read_text(encoding="utf-8") == manifest.replace(
        team_line, team_line + "  - cursor\n"
    ), "apm targets add cursor did not append one line with comments and order kept"
    shared = driver.run(ben, ["install"], terminal_stdin=PTY)
    assert shared.returncode == 0, (shared.stdout, shared.stderr)
    lock = yaml.safe_load((ben.project / LOCKFILE).read_text(encoding="utf-8"))
    was = yaml.safe_load(team[LOCKFILE].decode())
    keys = ("kind", "target", "value", "runtime", "scope")
    records = [tuple(row[key] for key in keys) for row in lock["deployments"]]
    assert len(records) == len(set(records)), f"duplicate lock records: {records}"
    cursor_files = {row["value"] for row in lock["deployments"] if row["target"] == "cursor"}
    for path in personal:
        assert path in cursor_files, f"the lock has no cursor record for {path}"
    claude_rows = [row for row in lock["deployments"] if row["target"] == TEAM]
    assert claude_rows == [row for row in was["deployments"] if row["target"] == TEAM]
    for receipt in (ben.project / ".git").rglob("personal-receipt.json"):
        assert "cursor" not in receipt.read_text(encoding="utf-8"), f"{receipt} keeps cursor"
    exclude_file = ben.project / _EXCLUDE
    exclude = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    for path in personal:
        assert not {path, f"/{path}"} & set(exclude.splitlines()), f"{path} is still excluded"
        assert ben.git("check-ignore", "--quiet", path, check=False).returncode == 1, path
    servers = json.loads((ben.project / ".cursor/mcp.json").read_text(encoding="utf-8"))
    assert "lint" in servers["mcpServers"], "the team's cursor did not get the MCP server"
    changed = {line[3:] for line in ben.status()}
    assert {"apm.yml", LOCKFILE, ".cursor/mcp.json", *personal} <= changed, sorted(changed)
    assert changed <= {"apm.yml", LOCKFILE, ".cursor/mcp.json", ".gitattributes", *personal}, (
        sorted(changed)
    )


def test_j_ben_control_a_teammate_on_the_team_harness_has_nothing_personal(
    tmp_path: Path,
) -> None:
    """Negative control: Carol runs the team's own harness, so nothing is hers to exclude."""
    world = TeamWorld(tmp_path)
    _team_project(world)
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


# Today nothing is personal: Ben's Cursor gets nothing on a Copilot team.
_SHARED_ROOT = KnownFailure(
    "#5955",
    "a teammate's own harness gets nothing on a team whose harness reads a shared root",
    r"ben on a copilot team: cursor has no \.cursor/rules/triage\.mdc",
    kind="deferred-design",
)


@_SHARED_ROOT.mark()
def test_j_ben_control_r1_a_team_read_root_never_gets_personal_files(tmp_path: Path) -> None:
    """R1: Copilot reads the skill root Cursor deploys to; Ben's Cursor adds nothing there.

    The team's skills there are byte-identical to Cursor's, so the overlay reuses
    them silently (#6608 plan_personal); a differing personal skill would be
    withheld with one [!] line. Either way no personal file lands in the root.
    """
    assert _primitive_dir("copilot", "skills") == CURSOR_SKILLS, "R1 needs a shared skill root"
    world = TeamWorld(tmp_path)
    _team_project(world, "copilot", cursor_mcp=False)
    ben = world.dev("ben", harness="cursor")
    ben.env.update(CURSOR_SESSION)
    team = _committed(ben)
    assert {f"{CURSOR_SKILLS}/{name}/SKILL.md" for name in PACKAGES} <= set(team), sorted(team)

    result = driver.run(ben, ["install"], terminal_stdin=PTY)

    assert result.returncode == 0, (result.stdout, result.stderr)
    for name in RULE_PACKAGES:
        rule = f"{CURSOR_RULES}/{name}.mdc"
        assert (ben.project / rule).is_file(), f"ben on a copilot team: cursor has no {rule}"
        assert ben.git("check-ignore", "--quiet", rule, check=False).returncode == 0, rule
    assert _committed(ben) == team, "a personal deploy rewrote a team-read file"
    exclude_file = ben.project / _EXCLUDE
    excluded = (
        exclude_file.read_text(encoding="utf-8").splitlines() if exclude_file.is_file() else []
    )
    in_root = [line for line in excluded if line.lstrip("/").startswith(CURSOR_SKILLS + "/")]
    assert in_root == [], f"personal entries in the team-read root: {in_root}"
    on_disk = sorted(
        p.relative_to(ben.project).as_posix()
        for p in (ben.project / CURSOR_SKILLS).rglob("*")
        if p.is_file()
    )
    assert on_disk == sorted(path for path in team if path.startswith(CURSOR_SKILLS + "/"))
    warned = [line for line in _lines(result.stdout) if line.startswith("[!]")]
    assert not [line for line in warned if CURSOR_SKILLS in line], f"reused, not withheld: {warned}"
    assert (ben.project / LOCKFILE).read_bytes() == team[LOCKFILE]
    assert ben.git("status", "--short", "--untracked-files=all").stdout == ""
