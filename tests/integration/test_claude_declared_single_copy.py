"""A declared Claude-only team: Claude reads each instruction exactly once (#7014).

Installed-CLI chain for ``targets: [claude]``. Install keeps every instruction it
renders as a ``.claude/rules/`` file, and compile leaves out of ``AGENTS.md`` the
instructions the committed lock records as team Claude rules. So at every step
(install, compile, install again) each body reaches Claude exactly once, never
twice and never zero times. Any other team (``[claude, codex]``, or a team inferred
without ``targets:``) keeps ``AGENTS.md`` complete for every reader (#5393, #6981).

"What Claude reads" is modelled as Claude Code loads it: every ``.claude/rules/``
file, plus each directory's ``CLAUDE.md`` with its ``@AGENTS.md`` import expanded
(or the ``AGENTS.md`` alone where no ``CLAUDE.md`` sits beside it).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, output, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-agents-md-instruction-routing"),
]

_INSTRUCTIONS = {
    "style": ('"**"', "STYLE_BODY always applies."),
    "src": ('"src/**"', "SRC_BODY applies under src."),
    "nested": ('"src/a/**"', "NESTED_BODY applies under src/a."),
    "py": ('"**/*.py"', "PY_BODY applies to Python files."),
}
_MARKERS = tuple(body.split()[0] for _, body in _INSTRUCTIONS.values())


def _instruction(apply_to: str, body: str) -> str:
    return f"---\ndescription: d\napplyTo: {apply_to}\n---\n{body}\n"


def _seed(project: Path, targets: str | None = "[claude]", dependencies: str = "") -> Path:
    declared = f"targets: {targets}\n" if targets is not None else ""
    write(project / "apm.yml", f"name: proj\nversion: 1.0.0\n{declared}{dependencies}")
    for stem, (apply_to, body) in _INSTRUCTIONS.items():
        write(project / f".apm/instructions/{stem}.instructions.md", _instruction(apply_to, body))
    for name in ("a", "b", "c", "d"):
        write(project / f"src/{name}/mod.py", "x = 1\n")
    return project


def _claude_reads(project: Path) -> list[str]:
    """The texts Claude Code loads for this project."""
    rules = project / ".claude" / "rules"
    texts = [path.read_text(encoding="utf-8") for path in sorted(rules.rglob("*.md"))]
    contexts = {
        path.parent
        for path in project.rglob("*.md")
        if path.name in ("AGENTS.md", "CLAUDE.md")
        and "apm_modules" not in path.relative_to(project).parts
    }
    for directory in sorted(contexts):
        claude_md, agents_md = directory / "CLAUDE.md", directory / "AGENTS.md"
        if not claude_md.is_file():
            texts.append(agents_md.read_text(encoding="utf-8"))
            continue
        agents = agents_md.read_text(encoding="utf-8") if agents_md.is_file() else ""
        lines = claude_md.read_text(encoding="utf-8").splitlines()
        texts.append("\n".join(agents if line == "@AGENTS.md" else line for line in lines))
    return texts


def _copies(project: Path, markers: tuple[str, ...]) -> dict[str, int]:
    texts = _claude_reads(project)
    return {marker: sum(text.count(marker) for text in texts) for marker in markers}


def _agents_md_text(project: Path) -> str:
    return "".join(
        path.read_text(encoding="utf-8")
        for path in sorted(project.rglob("AGENTS.md"))
        if "apm_modules" not in path.relative_to(project).parts
    )


def _context_files(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*.md"))
        if path.name in ("AGENTS.md", "CLAUDE.md")
        and "apm_modules" not in path.relative_to(project).parts
    }


def test_each_instruction_reaches_claude_exactly_once_at_every_step(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Always-on, directory and file-glob instructions: one copy after the first
    install, after compile, after the next install and after a recompile."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _seed(scenario.isolated.work_root / "proj")
    once = dict.fromkeys(_MARKERS, 1)

    for step in ("install", "compile", "install", "compile"):
        args = ("install", "--no-policy") if step == "install" else ("compile",)
        result = output(scenario.run(*args, cwd=project))
        assert "[x]" not in result, (step, result)
        assert _copies(project, _MARKERS) == once, (step, result)


def _two_named_shared(root: Path) -> str:
    """Two packages ship an instruction named 'shared'; install keeps the first's rule."""
    for name, marker in (("pa", "A_SHARED"), ("pb", "B_SHARED")):
        write(root / f"{name}/apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(
            root / f"{name}/.apm/instructions/shared.instructions.md",
            _instruction('"**/*.py"', f"{marker} body."),
        )
    return "dependencies:\n  apm:\n    - path: ../pa\n    - path: ../pb\n"


def test_an_instruction_install_does_not_deploy_reaches_claude_through_agents_md(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Never zero copies: a local instruction whose rule path holds a file APM does
    not manage stays in AGENTS.md, because the lock records no team rule for it, and
    of two same-named instructions the one install kept as the rule is read once.
    (Compile keeps one instruction per name for every team, so the other package's
    body is in neither file, as before #7014.)"""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    work = scenario.isolated.work_root
    project = _seed(work / "proj", dependencies=_two_named_shared(work))
    write(project / ".apm/instructions/mine.instructions.md", _instruction('"**/*.ts"', "MINE."))
    # Install has no per-file policy block (a block fails the whole install), so an
    # unmanaged file at the rule path is the witness for "a rule install skipped".
    write(project / ".claude/rules/mine.md", "My own rule, not managed by APM.\n")
    markers = (*_MARKERS, "A_SHARED", "MINE.")

    installed = output(scenario.run("install", "--no-policy", cwd=project))
    assert "kept pa's (declared first), skipped pb's" in installed, installed
    assert "not managed by APM" in installed, installed
    for step in ("compile", "install", "compile"):
        args = ("install", "--no-policy") if step == "install" else ("compile",)
        result = output(scenario.run(*args, cwd=project))
        assert _copies(project, markers) == dict.fromkeys(markers, 1), (step, result)


def test_a_mixed_team_keeps_agents_md_complete(tmp_path: Path, apm_binary_path: Path) -> None:
    """Declared [claude, codex]: Codex reads only AGENTS.md, so it carries every
    instruction at every step (#5393, #6981)."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _seed(scenario.isolated.work_root / "proj", targets="[claude, codex]")

    for step in ("install", "compile", "install", "compile"):
        args = ("install", "--no-policy") if step == "install" else ("compile",)
        result = output(scenario.run(*args, cwd=project))
        assert "[x]" not in result, (step, result)
        if step == "compile":
            text = _agents_md_text(project)
            assert all(marker in text for marker in _MARKERS), (step, result, text)


def _clone(origin: Path, clone: Path) -> Path:
    """A teammate's clone: the committed sources, declaration and lock, nothing local."""
    clone.mkdir(parents=True)
    for name in ("apm.yml", "apm.lock.yaml", ".apm", "src"):
        source = origin / name
        if source.is_dir():
            shutil.copytree(source, clone / name)
        else:
            shutil.copy2(source, clone / name)
    return clone


def test_clones_of_one_commit_compile_the_same_files_whatever_their_harness_folders(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The author after install and a teammate's clone with a personal harness and a
    foreign rule file (same sources, declaration and committed lock) compile
    byte-equal AGENTS.md and CLAUDE.md. Negative control: adding codex to the
    declaration on both makes AGENTS.md complete, identically."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    author = _seed(scenario.isolated.work_root / "author")
    scenario.run("install", "--no-policy", cwd=author)
    teammate = _clone(author, scenario.isolated.work_root / "teammate")
    write(teammate / ".cursor/rules/mine.mdc", "my rule\n")
    write(teammate / ".claude/rules/someone-else.md", "# not ours\n")

    for root in (author, teammate):
        compiled = output(scenario.run("compile", cwd=root))
        assert "[x]" not in compiled, compiled
    assert _context_files(author) == _context_files(teammate)
    assert not any(marker in _agents_md_text(author) for marker in _MARKERS)

    for root in (author, teammate):
        manifest = root / "apm.yml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8").replace("[claude]", "[claude, codex]"),
            encoding="utf-8",
        )
        scenario.run("compile", cwd=root)
    assert _context_files(author) == _context_files(teammate)
    assert all(marker in _agents_md_text(author) for marker in _MARKERS)


def test_the_first_compile_after_an_upgrade_clears_the_stale_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A project that compiled AGENTS.md before #7014 (no lock, no rules): the
    upgrade's first install writes the rules (Claude reads the stale AGENTS.md copy
    too, the accepted one-time artifact). The first compile names the AGENTS.md
    files it no longer writes, and its printed remedy removes them; from then on
    each instruction reaches Claude exactly once."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _seed(scenario.isolated.work_root / "proj")
    scenario.run("compile", cwd=project)  # no lock yet: AGENTS.md carries everything
    assert _copies(project, _MARKERS) == dict.fromkeys(_MARKERS, 1)
    scenario.run("install", "--no-policy", cwd=project)

    first = output(scenario.run("compile", cwd=project))
    assert "Run 'apm compile --clean' to remove the orphaned AGENTS.md files." in first, first
    for step in ("compile --clean", "install", "compile"):
        args = ("install", "--no-policy") if step == "install" else tuple(step.split())
        result = output(scenario.run(*args, cwd=project))
        assert _copies(project, _MARKERS) == dict.fromkeys(_MARKERS, 1), (step, result)


def test_audit_ci_judges_the_narrowed_agents_md_as_current(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """agents-md-current compares the narrowed AGENTS.md a declared [claude] team
    compiles (the lock's Claude rules left out): current after compile, out of date
    after a source edit, current again after the printed 'apm compile'. The root
    AGENTS.md carries a compile-only instruction beside the left-out always-on one, so
    a check judging the un-narrowed content fails the first audit."""
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = _seed(scenario.isolated.work_root / "proj")
    team = project / "team.instructions.md"  # compile-only: AGENTS.md carries it
    write(team, _instruction('"**"', "TEAM_BODY applies everywhere."))
    scenario.run("install", "--no-policy", cwd=project)
    scenario.run("compile", "--clean", cwd=project)
    narrowed = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert "TEAM_BODY" in narrowed, narrowed
    assert not any(marker in _agents_md_text(project) for marker in _MARKERS), narrowed

    current = output(scenario.run("audit", "--ci", cwd=project))
    write(team, _instruction('"**"', "TEAM_BODY applies everywhere, version 2."))
    stale = output(scenario.run("audit", "--ci", cwd=project, expect=1))
    scenario.run("compile", cwd=project)
    again = output(scenario.run("audit", "--ci", cwd=project))

    assert "agents-md-current" in current and "out of date" not in current, current
    assert "agents-md-current" in stale and "AGENTS.md is out of date" in stale, stale
    assert "out of date" not in again, again
