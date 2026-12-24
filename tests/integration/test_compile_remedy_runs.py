"""A printed ``apm compile`` remedy runs as printed and has work to do (#6976).

G1/J34 S4: under ``targets: []`` a plain ``apm compile`` writes only the team's
AGENTS.md (#6981), so a remedy whose outputs are a personal harness file names that
harness, and every other compile remedy keeps the plain command. G4/G9 S3: Claude
loads a path-scoped instruction from its ``.claude/rules/`` copy, so the hint names
Claude only when a compile would change what Claude reads.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-remediation-advice")]


def _isolate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: Path, *, claude: bool
) -> None:
    (tmp_path / "home" / (".claude" if claude else "")).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "APM_NON_INTERACTIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(project)


def _registry_project(root: Path, *, declared: bool) -> None:
    data = {
        "name": "test-project",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["acme/tools"] if declared else []},
    }
    (root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    package = root / "apm_modules" / "acme" / "tools"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / "apm.yml").write_text("name: tools\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "instructions" / "glossary.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nUse the agreed team glossary.\n", encoding="utf-8"
    )


def _empty_team_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    project = tmp_path / "project"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: []\n", encoding="utf-8")
    (project / ".apm" / "instructions" / "kind.instructions.md").write_text(
        '---\napplyTo: "**"\ndescription: kind\n---\nBe kind.\n', encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    _isolate(tmp_path, monkeypatch, project, claude=True)
    return project


def _printed_command(sentence: str) -> list[str]:
    """The quoted 'apm ...' command of a printed remedy sentence, as argv after 'apm'."""
    start = sentence.find("'apm ")
    end = sentence.find("'", start + 1)
    assert start != -1 and end != -1, sentence
    return sentence[start + 1 : end].split()[1:]


_ORPHAN = "docs/AGENTS.md"
_USERS = "notes/AGENTS.md"
_STAGED = "Use the agreed team glossary."


def _stage_team_work(project: Path, entry_name: str) -> None:
    """The AGENTS.md work each remedy promises: an orphan a distributed compile wrote
    (beside a user's own AGENTS.md it must keep), or staged instructions to merge."""
    if entry_name == "ORPHANED_AGENTS_MD":
        from apm_cli.compilation.constants import DISTRIBUTED_AGENTS_MD_GENERATED_MARKER

        (project / "docs").mkdir()
        (project / _ORPHAN).write_text(
            f"{DISTRIBUTED_AGENTS_MD_GENERATED_MARKER}\n# old\n", encoding="utf-8"
        )
        (project / "notes").mkdir()
        (project / _USERS).write_text("# Ours\n\nHand-written.\n", encoding="utf-8")
    if entry_name == "BUNDLE_INSTRUCTIONS_STAGED":
        staged = project / "apm_modules" / "acme" / "tools" / ".apm" / "instructions"
        staged.mkdir(parents=True)
        (staged.parent.parent / "apm.yml").write_text(
            "name: tools\nversion: 1.0.0\n", encoding="utf-8"
        )
        (staged / "glossary.instructions.md").write_text(
            f"---\napplyTo: '**'\n---\n{_STAGED}\n", encoding="utf-8"
        )
        manifest = project / "apm.yml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8") + "dependencies:\n  apm:\n    - acme/tools\n",
            encoding="utf-8",
        )


@pytest.mark.parametrize(
    "entry_name", ["ROOT_CONTEXT_COMPILE", "BUNDLE_INSTRUCTIONS_STAGED", "ORPHANED_AGENTS_MD"]
)
def test_a_team_agents_md_remedy_under_an_empty_team_runs_as_printed(
    tmp_path, monkeypatch: pytest.MonkeyPatch, entry_name: str
) -> None:
    """#6981 x G1/J34 S4 (QL): under ``targets: []`` a plain ``apm compile`` writes the
    team's AGENTS.md, so a remedy whose work is that file keeps the plain command. The
    printed remedy, run verbatim, exits 0 and does what it promised."""
    from apm_cli import core
    from apm_cli.cli import cli
    from apm_cli.core.remediation import runnable_compile

    project = _empty_team_project(tmp_path, monkeypatch)
    _stage_team_work(project, entry_name)
    entry = getattr(core.remediation, entry_name)

    printed = runnable_compile(entry, project, ["claude"]).bind(outputs="AGENTS.md").sentence()
    argv = _printed_command(printed)
    result = CliRunner().invoke(cli, argv)

    assert "--target" not in argv, printed
    assert result.exit_code == 0, (printed, result.output)
    agents_md = project / "AGENTS.md"
    if entry_name == "ORPHANED_AGENTS_MD":
        assert not (project / _ORPHAN).exists(), (printed, result.output)
        assert (project / _USERS).read_text(encoding="utf-8") == "# Ours\n\nHand-written.\n"
    elif entry_name == "BUNDLE_INSTRUCTIONS_STAGED":
        assert _STAGED in agents_md.read_text(encoding="utf-8"), (printed, result.output)
    else:
        assert "Be kind." in agents_md.read_text(encoding="utf-8"), (printed, result.output)
    assert not (project / "CLAUDE.local.md").exists(), (printed, result.output)


def test_a_personal_file_remedy_under_an_empty_team_names_the_harness(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1/J34 S4: a remedy whose outputs are the developer's personal harness file names
    that harness; run as printed it writes CLAUDE.local.md and no team file."""
    from apm_cli.cli import cli
    from apm_cli.core.remediation import ROOT_CONTEXT_COMPILE, runnable_compile

    project = _empty_team_project(tmp_path, monkeypatch)

    remedy = runnable_compile(ROOT_CONTEXT_COMPILE, project, ["claude"], personal_outputs=True)
    printed = remedy.bind(outputs="CLAUDE.local.md").sentence()
    argv = _printed_command(printed)
    result = CliRunner().invoke(cli, argv)

    assert argv[:3] == ["compile", "--target", "claude"], printed
    assert result.exit_code == 0, (printed, result.output)
    assert "Be kind." in (project / "CLAUDE.local.md").read_text(encoding="utf-8")
    assert not (project / "AGENTS.md").exists(), (printed, result.output)
    assert not (project / "CLAUDE.md").exists(), (printed, result.output)


def test_a_plain_compile_under_an_empty_team_writes_only_the_team_agents_md(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control (#6981 amendment): under ``targets: []`` a plain ``apm compile`` exits 0
    and writes the team's AGENTS.md and no harness file."""
    from apm_cli.cli import cli

    project = _empty_team_project(tmp_path, monkeypatch)

    result = CliRunner().invoke(cli, ["compile"])

    assert result.exit_code == 0, result.output
    assert "Be kind." in (project / "AGENTS.md").read_text(encoding="utf-8")
    for harness_file in ("CLAUDE.md", "CLAUDE.local.md", "GEMINI.md"):
        assert not (project / harness_file).exists(), (harness_file, result.output)


def test_compile_hint_uses_configured_section_markers(tmp_path, monkeypatch):
    from apm_cli.cli import cli

    project = _empty_team_project(tmp_path, monkeypatch)
    # No update notice: the hint below is executed, so no other printed command may be.
    monkeypatch.setenv("APM_E2E_TESTS", "1")
    manifest = project / "apm.yml"
    config = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    settings = {"start_marker": "<!-- team:start -->", "end_marker": "<!-- team:end -->"}
    config["compilation"] = {"agents_md": settings}
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    agents = project / "AGENTS.md"
    agents.write_text("# Our guide\n", encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(cli, ["compile"])
    assert result.exit_code == 0, result.output
    assert agents.read_text(encoding="utf-8") == "# Our guide\n"
    hints = [line for line in result.output.splitlines() if "'apm compile" in line]
    assert len(hints) == 1, result.output
    hint = " ".join(hints[0].split())
    assert "add '<!-- team:start -->' and '<!-- team:end -->'" in hint, hint
    assert "compilation.agents_md.mode: managed_section" in hint, hint

    settings["mode"] = "managed_section"
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    agents.write_text(
        "# Our guide\n<!-- team:start -->\n<!-- team:end -->\nFooter\n", encoding="utf-8"
    )
    result = runner.invoke(cli, _printed_command(hint))
    assert result.exit_code == 0, result.output
    text = agents.read_text(encoding="utf-8")
    assert text.startswith("# Our guide\n<!-- team:start -->\n")
    assert text.endswith("<!-- team:end -->\nFooter\n")
    assert "Be kind." in text


def test_removal_hint_under_an_empty_team_names_the_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1/J34 S4: under ``targets: []`` a plain ``apm compile`` exits 2, so install's
    and the removal's compile hint name the developer's harness (here Claude): the
    printed command runs. (prune shares the removal hint; a local package is never
    orphaned, so uninstall drives it.)"""
    project = tmp_path / "project"
    kit = project / "packages" / "kit"
    (kit / ".apm" / "instructions").mkdir(parents=True)
    (kit / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")
    (kit / ".apm" / "instructions" / "style.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nUse the agreed team glossary.\n", encoding="utf-8"
    )
    declared = "name: p\nversion: 1.0.0\ntargets: []\n"
    manifest = project / "apm.yml"
    manifest.write_text(
        declared + "dependencies:\n  apm:\n    - path: ./packages/kit\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    _isolate(tmp_path, monkeypatch, project, claude=True)
    from apm_cli.cli import cli

    installed = CliRunner().invoke(cli, ["install"])
    compiled = CliRunner().invoke(cli, ["compile", "--target", "claude"])
    removed = CliRunner().invoke(cli, ["uninstall", "./packages/kit"])

    hint = "Run 'apm compile --target claude' to update"
    assert installed.exit_code == 0, installed.output
    assert compiled.exit_code == 0, compiled.output
    assert (project / "CLAUDE.local.md").is_file(), compiled.output
    assert removed.exit_code == 0, removed.output
    assert hint in installed.output, installed.output
    assert hint in removed.output, removed.output
    # Only your personal file may still carry it (QL ruling, #6993 T2).
    assert "CLAUDE.local.md may be stale." in removed.output, removed.output
    assert "Run 'apm compile' to" not in installed.output + removed.output


@pytest.mark.parametrize("command", ["uninstall", "prune"])
def test_removing_a_never_compiled_claude_instruction_names_no_compile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """G4/G9 S3 (J08 step 3, J38 steps 7-8): Claude loaded the removed instruction from
    its .claude/rules/ copy, which the removal deleted; no compiled file carries it, so
    `apm compile` has nothing to do and the removal names no compile remedy."""
    project = tmp_path / "project"
    project.mkdir()
    _isolate(tmp_path, monkeypatch, project, claude=False)
    _registry_project(project, declared=command == "uninstall")
    from apm_cli.cli import cli

    result = CliRunner().invoke(
        cli, ["uninstall", "acme/tools"] if command == "uninstall" else ["prune"]
    )

    assert result.exit_code == 0, result.output
    assert not (project / "apm_modules" / "acme" / "tools").exists()
    assert "Instructions removed for" not in result.output, result.output
    assert "Run 'apm compile" not in result.output, result.output


@pytest.mark.parametrize(
    ("targets", "named"),
    [
        pytest.param("[claude]", None, id="claude"),
        pytest.param("[claude, gemini]", "gemini", id="claude-gemini"),
    ],
)
def test_installing_a_path_scoped_instruction_names_no_compile_for_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, targets: str, named: str | None
) -> None:
    """G4/G9 S3: .claude/rules/ delivers a path-scoped instruction to Claude, so install
    names no compile remedy for Claude (a compile would write nothing for it); a
    compile-only harness beside it is still named."""
    project = tmp_path / "project"
    kit = project / "packages" / "kit"
    (kit / ".apm" / "instructions").mkdir(parents=True)
    (kit / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")
    (kit / ".apm" / "instructions" / "py.instructions.md").write_text(
        "---\napplyTo: '**/*.py'\n---\nType every function.\n", encoding="utf-8"
    )
    (project / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\ntargets: {targets}\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    _isolate(tmp_path, monkeypatch, project, claude=False)
    from apm_cli.cli import cli

    result = CliRunner().invoke(cli, ["install"])

    assert result.exit_code == 0, result.output
    assert (project / ".claude" / "rules" / "py.md").is_file(), result.output
    hints = [line for line in result.output.splitlines() if "Run 'apm compile" in line]
    if named is None:
        assert hints == [], result.output
    else:
        assert len(hints) == 1 and named in hints[0].lower() and "claude" not in hints[0].lower(), (
            result.output
        )


def test_a_users_dot_claude_memory_still_gets_the_root_claude_md_the_hint_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for J34 step 2: a user's .claude/CLAUDE.md does not stand in for the root
    CLAUDE.md. Install names Claude, the printed compile writes the root CLAUDE.md that
    imports the hand-written AGENTS.md, and .claude/CLAUDE.md stays byte-identical."""
    project = tmp_path / "project"
    kit = project / "packages" / "kit"
    (kit / ".apm" / "instructions").mkdir(parents=True)
    (kit / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")
    (kit / ".apm" / "instructions" / "kind.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nKeep reviews kind.\n", encoding="utf-8"
    )
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
        encoding="utf-8",
    )
    (project / "AGENTS.md").write_text("# Team agents\n\nHand-written.\n", encoding="utf-8")
    memory = project / ".claude" / "CLAUDE.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("# My project memory\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    _isolate(tmp_path, monkeypatch, project, claude=False)
    from apm_cli.cli import cli

    installed = CliRunner().invoke(cli, ["install"])
    compiled = CliRunner().invoke(cli, ["compile"])

    assert installed.exit_code == 0, installed.output
    assert "Instructions installed for claude. Run 'apm compile'" in installed.output
    assert compiled.exit_code == 0, compiled.output
    assert "Generated 1 CLAUDE.md file (imports AGENTS.md)" in compiled.output
    assert "@AGENTS.md" in (project / "CLAUDE.md").read_text(encoding="utf-8")
    assert memory.read_text(encoding="utf-8") == "# My project memory\n"
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "# Team agents\n\nHand-written.\n"


def _local_kit(project: Path, targets: str, body: str) -> Path:
    kit = project / "packages" / "kit"
    (kit / ".apm" / "instructions").mkdir(parents=True, exist_ok=True)
    (kit / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")
    instruction = kit / ".apm" / "instructions" / "kind.instructions.md"
    instruction.write_text(f"---\napplyTo: '**'\n---\n{body}\n", encoding="utf-8")
    (project / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\ntargets: {targets}\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    return instruction


def test_an_empty_team_names_no_compile_for_a_harness_without_a_personal_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under targets: [] compile writes only a harness's personal instruction file; Codex
    has none, so `apm compile --target codex` would compile nothing and is not printed."""
    project = tmp_path / "project"
    _local_kit(project, "[]", "Keep reviews kind.")
    (tmp_path / "home" / ".codex").mkdir(parents=True)
    _isolate(tmp_path, monkeypatch, project, claude=False)
    from apm_cli.cli import cli

    installed = CliRunner().invoke(cli, ["install", "--target", "codex"])
    removed = CliRunner().invoke(cli, ["uninstall", "./packages/kit"])

    assert installed.exit_code == 0, installed.output
    assert removed.exit_code == 0, removed.output
    assert "apm compile --target codex" not in installed.output + removed.output
    assert "Run 'apm compile" not in installed.output + removed.output


def test_removing_an_instruction_updated_since_the_last_compile_still_names_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A compiled AGENTS.md still carries the old version of an updated, never
    recompiled instruction; removing it names the compile that drops that text."""
    from apm_cli.compilation.claude_agents_md import instruction_fingerprint
    from apm_cli.core.agents_md_compile_record import write_record

    project = tmp_path / "project"
    _local_kit(project, "[claude]", "Keep reviews short.")
    _isolate(tmp_path, monkeypatch, project, claude=False)
    from apm_cli.cli import cli

    installed = CliRunner().invoke(cli, ["install"])
    # An earlier compile wrote AGENTS.md from version 1 of the instruction.
    (project / "AGENTS.md").write_text("Keep reviews kind.\n", encoding="utf-8")
    write_record(
        project,
        {
            "AGENTS.md": {
                "sha256": "0" * 64,
                "instructions": [instruction_fingerprint("**", "Keep reviews kind.\n")],
            }
        },
    )
    removed = CliRunner().invoke(cli, ["uninstall", "./packages/kit"])

    assert installed.exit_code == 0, installed.output
    assert removed.exit_code == 0, removed.output
    assert "Instructions removed for claude. Run 'apm compile'" in removed.output
