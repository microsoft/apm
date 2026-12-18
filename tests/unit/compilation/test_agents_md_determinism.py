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


_TS = '---\ndescription: ts\napplyTo: "**/*.ts"\n---\nPrefer interfaces.\n'
_LOCKED_SOURCES = {
    ".apm/instructions/py.instructions.md": _PY,
    ".apm/instructions/kind.instructions.md": _ALWAYS,
    ".apm/instructions/ts.instructions.md": _TS,
    "docs/spec.instructions.md": _COMPILE_ONLY,
}


def _lock(root: Path, rules: tuple[str, ...]) -> None:
    """The committed lock: install recorded these team Claude rules for the project."""
    lines = "".join(f"- .claude/rules/{name}.md\n" for name in rules)
    (root / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\napm_version: 0.42.0\nmanifest_targets:\n- claude\n"
        f"dependencies: []\nlocal_deployed_files:\n{lines}",
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("targets", "omitted"),
    [
        pytest.param("[claude]", ("Type every function.", "Be kind in reviews."), id="claude-only"),
        pytest.param("[claude, codex]", (), id="mixed-team"),
    ],
)
def test_a_declared_claude_team_omits_what_its_lock_records_as_claude_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    targets: str,
    omitted: tuple[str, ...],
) -> None:
    """#7014: under exactly [claude], AGENTS.md leaves out the instructions the
    committed lock records as team .claude/rules files, so Claude reads each once.
    It keeps an instruction with no recorded rule (ts) and a compile-only one (docs).
    The verdict reads the declaration and the lock, never the rule files on disk or
    --target: a fresh clone, the author after install and a clone with foreign rules,
    compiled for claude or for a personal codex, write the same bytes. Any other
    team keeps AGENTS.md complete (negative control)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fresh = _project(tmp_path / "fresh", targets, _LOCKED_SOURCES)
    _lock(fresh, ("py", "kind"))
    installed = tmp_path / "installed"
    shutil.copytree(fresh, installed)
    _installed(installed, "claude")
    (installed / ".claude" / "rules" / "ts.md").unlink()
    foreign = tmp_path / "foreign"
    shutil.copytree(installed, foreign)
    _foreign(foreign)

    outputs = {
        (name, target): {
            path: body
            for path, body in _compiled(tmp_path / name, target).items()
            if path.endswith("AGENTS.md")
        }
        for name in ("fresh", "installed", "foreign")
        for target in ("claude", "codex")
    }

    first = outputs["fresh", "claude"]
    assert all(files == first for files in outputs.values()), {
        key: sorted(files) for key, files in outputs.items()
    }
    text = b"".join(first.values()).decode("utf-8")
    for line in ("Type every function.", "Be kind in reviews.", "Prefer interfaces."):
        assert (line not in text) == (line in omitted), text
    assert "Cite the spec." in text, text


@pytest.mark.parametrize(
    "lock",
    [
        pytest.param("lockfile_version: '4'\ndependencies: [\n", id="garbage-yaml"),
        pytest.param("- .claude/rules/py.md\n- .claude/rules/kind.md\n", id="non-mapping"),
        pytest.param("", id="empty"),
        pytest.param(None, id="absent"),
    ],
)
def test_an_unreadable_lock_omits_nothing_from_a_claude_only_agents_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock: str | None
) -> None:
    """#7014 fail-safe: under exactly [claude], a lock compile cannot read as a mapping
    (garbage YAML, a list, an empty file) or no lock at all records no Claude rule, so
    AGENTS.md keeps every instruction, whatever rule files sit on disk (never zero)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = _project(tmp_path / "p", "[claude]", _LOCKED_SOURCES)
    _installed(root, "claude")
    if lock is not None:
        (root / "apm.lock.yaml").write_text(lock, encoding="utf-8")

    text = b"".join(_compiled(root, "claude").values()).decode("utf-8")

    for line in ("Type every function.", "Be kind in reviews.", "Prefer interfaces."):
        assert line in text, text
