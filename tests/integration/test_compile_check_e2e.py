"""Installed CLI: a stale APM-owned AGENTS.md fails ``apm audit --ci`` (#6981).

Ben edits a team rule and forgets to compile: ``apm compile --check`` and
``apm audit --ci`` both fail and name ``apm compile``; after it, both pass. A
hand-written AGENTS.md without markers is never judged or touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, output, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-agents-md-instruction-routing"),
]

_RULE = '---\ndescription: tests\napplyTo: "**"\n---\nUse pytest for tests.\n'


def _team(scenario: Scenario) -> Path:
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
    write(project / ".apm/instructions/tests.instructions.md", _RULE)
    write(project / "src/app.py", "x = 1\n")
    return project


def test_a_stale_agents_md_fails_audit_ci_until_compile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _team(scenario)
    scenario.run("compile", cwd=project)
    assert "Use pytest for tests." in (project / "AGENTS.md").read_text(encoding="utf-8")
    scenario.run("compile", "--check", cwd=project)
    write(project / ".apm/instructions/tests.instructions.md", _RULE.replace("pytest", "pytest -x"))
    before = (project / "AGENTS.md").read_bytes()

    checked = output(scenario.run("compile", "--check", cwd=project, expect=1))
    audited = output(scenario.run("audit", "--ci", cwd=project, expect=1))

    assert "AGENTS.md is out of date" in checked, checked
    assert "Run 'apm compile' to update AGENTS.md." in checked, checked
    assert (project / "AGENTS.md").read_bytes() == before, "--check must write nothing"
    assert "agents-md-current" in audited and "AGENTS.md is out of date" in audited, audited
    scenario.run("compile", cwd=project)
    assert "Use pytest -x for tests." in (project / "AGENTS.md").read_text(encoding="utf-8")
    scenario.run("audit", "--ci", cwd=project)


def test_a_hand_written_agents_md_is_never_judged(tmp_path: Path, apm_binary_path: Path) -> None:
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _team(scenario)
    write(project / "AGENTS.md", "# Team\n\nOn-call: ping #platform\n")
    before = (project / "AGENTS.md").read_bytes()

    checked = output(scenario.run("compile", "--check", cwd=project))
    scenario.run("audit", "--ci", cwd=project)

    assert "out of date" not in checked, checked
    assert (project / "AGENTS.md").read_bytes() == before


@pytest.mark.parametrize(
    ("flags", "named"),
    [
        pytest.param(("--root", "out"), "--root", id="root"),
        pytest.param(("--global",), "--global", id="global"),
        pytest.param(("--target", "claude"), "--target", id="target"),
        pytest.param(("--dry-run",), "--dry-run", id="dry-run"),
    ],
)
def test_check_refuses_a_flag_that_selects_other_outputs(
    tmp_path: Path, apm_binary_path: Path, flags: tuple[str, ...], named: str
) -> None:
    """--check judges what a plain 'apm compile' writes here: a flag that selects
    another root, scope, target or a preview is refused (exit 2), never ignored."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _team(scenario)

    refused = output(scenario.run("compile", "--check", *flags, cwd=project, expect=2))

    assert f"Cannot use --check together with {named}" in refused, refused
    assert not (project / "AGENTS.md").exists() and not (project / "out").exists()


def test_an_unknown_team_gets_the_neutral_agents_md_after_one_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No targets: in a checkout git cannot read: the team is unknown, so compile says
    so once, as install does (targets.md), then writes only the harness-neutral AGENTS.md
    from the sources. It never guesses the team from this checkout's folders: a local
    .claude/ (with a rule copy of the instruction) neither drops the instruction from
    AGENTS.md nor gets a CLAUDE.md (INT record 7831882433)."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = scenario.isolated.work_root / "solo"
    write(project / "apm.yml", "name: solo\nversion: 1.0.0\n")
    write(project / ".apm/instructions/tests.instructions.md", _RULE)
    write(
        project / ".claude/rules/tests.md", '---\npaths:\n  - "**"\n---\n\nUse pytest for tests.\n'
    )
    write(project / ".git", f"gitdir: {tmp_path / 'missing-git-dir'}\n")

    compiled = output(scenario.run("compile", cwd=project))

    warning = (
        "The team's harnesses could not be inferred (git could not run in this checkout), "
        "so compile writes only the harness-neutral AGENTS.md from your sources."
    )
    assert compiled.count(warning) == 1, compiled
    assert compiled.index(warning) < compiled.index("Targets:"), compiled
    assert "Use pytest for tests." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert not (project / "CLAUDE.md").exists(), compiled


def test_a_readable_team_shapes_compile_without_a_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the same project in a checkout git can read, with .claude/ tracked, has
    Claude in its inferred team: no warning, and compile writes Claude's CLAUDE.md."""
    import subprocess

    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = scenario.isolated.work_root / "team"
    write(project / "apm.yml", "name: team\nversion: 1.0.0\n")
    write(project / ".apm/instructions/tests.instructions.md", _RULE)
    write(project / ".claude/settings.json", "{}\n")
    git = [
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
    ]
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "team")):
        subprocess.run(
            [*git, *args], cwd=project, env=scenario.env, check=True, capture_output=True
        )

    compiled = output(scenario.run("compile", cwd=project))

    assert "could not be inferred" not in compiled, compiled
    assert "Use pytest for tests." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert (project / "CLAUDE.md").is_file(), compiled


def test_a_parenthesised_context_link_compiles_and_checks_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7705: ``manual(v2).context.md`` resolves from the root AGENTS.md."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: demo\nversion: 1.0.0\ntargets: [codex]\n")
    write(project / ".apm/context/manual.context.md", "First\n")
    write(project / ".apm/context/manual(v2).context.md", "Second\n")
    write(
        project / ".apm/instructions/demo.instructions.md",
        '---\ndescription: Guides\napplyTo: "**"\n---\n'
        "[Plain](../context/manual.context.md)\n"
        "[Versioned](../context/manual(v2).context.md)\n",
    )

    compiled = output(scenario.run("compile", cwd=project))
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")

    assert "not found" not in compiled, compiled
    assert "[Plain](.apm/context/manual.context.md)" in agents, agents
    assert "[Versioned](.apm/context/manual(v2).context.md)" in agents, agents
    assert (project / ".apm/context/manual(v2).context.md").is_file()
    scenario.run("compile", "--check", cwd=project)


@pytest.mark.parametrize("case", ["missing", "notes", "marked", "team"])
def test_single_agents_personal_instructions(tmp_path: Path, case: str) -> None:
    """An empty inferred team leaves CLAUDE.local.md alone (#7617)."""
    from tests.lifecycle.team_world import TeamWorld

    dev = TeamWorld(tmp_path).dev("ana")
    # A root AGENTS.md would independently prevent a personal Claude write.
    dev.write("apm.yml", "name: proj\nversion: 1.0.0\ncompilation:\n  output: TEAM.md\n")
    dev.write(".apm/instructions/tests.instructions.md", _RULE)
    if case == "team":
        dev.write(".cursor/settings.json", "{}\n")
    dev.git("add", "-A")
    dev.git("commit", "-qm", "team")
    (dev.project / ".claude").mkdir()
    local = "CLAUDE.local.md"
    if case == "notes":
        dev.write(local, "Personal notes\r\n")
    elif case == "marked":
        from apm_cli.compilation.personal_instructions import MARK_END, MARK_START

        dev.write(local, f"{MARK_START}\nPrevious instructions\n{MARK_END}\n")

    before = dev.snapshot()
    compiled = dev.apm("compile", "--single-agents")
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    assert compiled.stdout.isascii() and compiled.stderr.isascii()
    after = dev.snapshot()
    assert "Use pytest for tests." in (dev.project / "TEAM.md").read_text(encoding="utf-8")
    expected = {**before, "TEAM.md": after["TEAM.md"]}
    if case == "team":
        assert "Use pytest for tests." in (dev.project / local).read_text(encoding="utf-8")
        expected[local] = after[local]
    assert after == expected

    checked = dev.apm("compile", "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert checked.stdout.isascii() and checked.stderr.isascii()
    assert dev.snapshot() == after
