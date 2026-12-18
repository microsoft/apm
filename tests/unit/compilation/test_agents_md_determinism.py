"""The APM-owned AGENTS.md depends only on the sources and the declared targets (#6981).

Under declared ``targets:`` the APM-written AGENTS.md stays complete for every
reader (#5393): compile never leaves an instruction out because a harness also
gets it as a native rule, so it never reads which rule files sit on disk. A
teammate's fresh clone, the author after ``apm install``, and a clone carrying a
personal harness and foreign rule files compile byte-identical AGENTS.md files.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-claude-agents-md-instruction-routing")]

_PY = '---\ndescription: py\napplyTo: "**/*.py"\n---\nType every function.\n'
_ALWAYS = '---\ndescription: kind\napplyTo: "**"\n---\nBe kind in reviews.\n'
_COMPILE_ONLY = '---\ndescription: docs\napplyTo: "docs/**"\n---\nCite the spec.\n'


def _project(root: Path, targets: str | None, sources: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    declared = f"targets: {targets}\n" if targets is not None else ""
    (root / "apm.yml").write_text(f"name: p\nversion: 1.0.0\n{declared}", encoding="utf-8")
    for relative, text in sources.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    return root


def _installed(root: Path, target: str) -> None:
    """Write the native rules ``apm install`` deploys for the project's own .apm/ sources."""
    for source in sorted((root / ".apm" / "instructions").glob("*.instructions.md")):
        stem = source.name.removesuffix(".instructions.md")
        text = source.read_text(encoding="utf-8")
        if target == "copilot":
            rule = root / ".github" / "instructions" / source.name
        else:
            apply_to = text.split('applyTo: "', 1)[1].split('"', 1)[0]
            body = text.split("---\n", 2)[2]
            text = f'---\npaths:\n  - "{apply_to}"\n---\n\n{body}'
            rule = root / ".claude" / "rules" / f"{stem}.md"
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_text(text, encoding="utf-8")


def _foreign(root: Path) -> None:
    """A personal harness folder and rule files no source of this project produced."""
    (root / ".cursor" / "rules").mkdir(parents=True)
    (root / ".cursor" / "rules" / "mine.mdc").write_text("my rule\n", encoding="utf-8")
    for rules in (root / ".claude" / "rules", root / ".github" / "instructions"):
        rules.mkdir(parents=True, exist_ok=True)
        (rules / "someone-else.md").write_text("# not ours\n", encoding="utf-8")


def _compiled(root: Path, target: object) -> dict[str, bytes]:
    result = AgentsCompiler(str(root)).compile(
        CompilationConfig(target=target, resolve_links=False, source_attribution=False)
    )
    assert result.success, result.errors
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*.md"))
        if path.name in ("AGENTS.md", "CLAUDE.md")
    }


_SHAPES = [
    # (targets, compile target, rule family, sources, text kept in AGENTS.md)
    pytest.param(
        "[claude]",
        "claude",
        "claude",
        {".apm/instructions/py.instructions.md": _PY},
        ("Type every function.",),
        id="claude-path-scoped-rule",
    ),
    pytest.param(
        "[claude]",
        "claude",
        "claude",
        {".apm/instructions/kind.instructions.md": _ALWAYS},
        ("Be kind in reviews.",),
        id="claude-always-on-routed",
    ),
    pytest.param(
        "[copilot]",
        "copilot",
        "copilot",
        {
            ".apm/instructions/py.instructions.md": _PY,
            "docs/spec.instructions.md": _COMPILE_ONLY,
        },
        ("Cite the spec.", "Type every function."),
        id="copilot-rule-and-compile-only",
    ),
    pytest.param(
        "[copilot, codex]",
        frozenset({"vscode", "agents"}),
        "copilot",
        {".apm/instructions/py.instructions.md": _PY},
        ("Type every function.",),
        id="mixed-team",
    ),
]


@pytest.mark.parametrize(("targets", "compile_target", "family", "sources", "kept"), _SHAPES)
def test_agents_md_bytes_do_not_depend_on_install_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    targets: str,
    compile_target: object,
    family: str,
    sources: dict[str, str],
    kept: tuple[str, ...],
) -> None:
    """Same sources and declared team: a fresh clone, the author after install, and
    a clone with foreign and personal files compile the same AGENTS.md bytes."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fresh = _project(tmp_path / "fresh", targets, sources)
    installed = tmp_path / "installed"
    shutil.copytree(fresh, installed)
    _installed(installed, family)
    foreign = tmp_path / "foreign"
    shutil.copytree(installed, foreign)
    _foreign(foreign)

    outputs = {
        name: _compiled(tmp_path / name, compile_target)
        for name in ("fresh", "installed", "foreign")
    }

    assert outputs["fresh"] == outputs["installed"] == outputs["foreign"], {
        name: sorted(files) for name, files in outputs.items()
    }
    text = b"".join(outputs["fresh"].values()).decode("utf-8")
    for line in kept:
        assert line in text, text


def test_an_undeclared_project_keeps_instructions_install_never_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No apm.yml targets: (target from --target or folder detection): install may never
    deliver a rule there, so compile keeps the instruction in AGENTS.md."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = _project(tmp_path / "p", None, {".apm/instructions/py.instructions.md": _PY})

    text = b"".join(_compiled(root, "copilot").values()).decode("utf-8")

    assert "Type every function." in text, text


# -- undeclared projects: the inferred team set decides (#6981, INT 7821613202) --

_SHAPED = {
    ".apm/instructions/srcdir.instructions.md": (
        '---\ndescription: s\napplyTo: "src/**"\n---\nSrc rule.\n'
    ),
    ".apm/instructions/py.instructions.md": _PY,
    ".apm/instructions/docs.instructions.md": _COMPILE_ONLY,
}


def _git(root: Path, *args: str) -> None:
    import os
    import subprocess

    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", *identity, *args], cwd=root, env=env, check=True, capture_output=True)


def _committed_project(root: Path, tracked: dict[str, str]) -> Path:
    """One undeclared project committed to git: its sources plus *tracked* files."""
    root.mkdir(parents=True)
    (root / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    for relative, text in {**_SHAPED, **tracked}.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for relative in ("src/a/x.py", "src/b/y.py", "lib/z.py"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x = 1\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "team")
    return root


def _personal_claude(root: Path) -> None:
    """An untracked personal Claude folder holding a rule for one of the sources."""
    rule = root / ".claude" / "rules" / "py.md"
    rule.parent.mkdir(parents=True)
    rule.write_text('---\npaths:\n  - "**/*.py"\n---\n\nType every function.\n', encoding="utf-8")


def _personal_codex(root: Path) -> None:
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text("model = 'x'\n", encoding="utf-8")


def _agents_md(root: Path, flag: str | None) -> dict[str, bytes]:
    """AGENTS.md bytes of a plain compile (or ``--target flag``) as the CLI resolves it."""
    from apm_cli.commands.compile.cli import _resolve_effective_target

    target = _resolve_effective_target(flag, root)[0]
    result = AgentsCompiler(str(root)).compile(
        CompilationConfig(target=target, resolve_links=False, source_attribution=False)
    )
    assert result.success, result.errors
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("AGENTS.md"))
    }


def _clones(tmp_path: Path, tracked: dict[str, str]) -> dict[str, Path]:
    origin = _committed_project(tmp_path / "origin", tracked)
    clones = {}
    for name, personal in (("claude-user", _personal_claude), ("codex-user", _personal_codex)):
        clone = tmp_path / name
        shutil.copytree(origin, clone)
        personal(clone)
        clones[name] = clone
    return clones


def test_undeclared_clones_compile_the_same_agents_md_whatever_their_personal_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same commit, no targets:, different untracked personal harness folders and a
    personal --target: every compile writes byte-equal AGENTS.md files, all instructions
    kept (the inferred team is empty: no lock, no tracked harness marker)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    clones = _clones(tmp_path, {})

    outputs = {name: _agents_md(root, None) for name, root in clones.items()}
    outputs["codex-user --target claude"] = _agents_md(clones["codex-user"], "claude")

    first = outputs["claude-user"]
    assert all(files == first for files in outputs.values()), {
        name: {path: len(body) for path, body in files.items()} for name, files in outputs.items()
    }
    text = b"".join(first.values()).decode("utf-8")
    for line in ("Src rule.", "Type every function.", "Cite the spec."):
        assert line in text, text


def test_a_committed_team_change_changes_agents_md_the_same_way_on_every_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: a tracked .claude/ puts Claude in the inferred team. AGENTS.md
    then takes Claude's directory placement, identically on both clones."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    without = _agents_md(_clones(tmp_path / "before", {})["codex-user"], None)
    clones = _clones(tmp_path / "after", {".claude/settings.json": "{}\n"})

    outputs = {name: _agents_md(root, None) for name, root in clones.items()}

    assert outputs["claude-user"] == outputs["codex-user"], {
        name: {path: len(body) for path, body in files.items()} for name, files in outputs.items()
    }
    assert outputs["codex-user"] != without, sorted(without)
