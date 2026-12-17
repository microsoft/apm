"""The APM-owned AGENTS.md depends only on the sources and the declared targets (#6981).

``apm compile`` leaves out of AGENTS.md an instruction that ``apm install``
delivers to every declared AGENTS.md reader as a native rule. That decision
reads the instruction sources and apm.yml ``targets:``, never which rule files
happen to sit on disk. So a teammate's fresh clone, the author after
``apm install``, and a clone carrying a personal harness and foreign rule files
compile byte-identical AGENTS.md files.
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
    # (id, targets, compile target, rule family, sources, text in, text out)
    pytest.param(
        "[claude]",
        "claude",
        "claude",
        {".apm/instructions/py.instructions.md": _PY},
        (),
        ("Type every function.",),
        id="claude-path-scoped-rule",
    ),
    pytest.param(
        "[claude]",
        "claude",
        "claude",
        {".apm/instructions/kind.instructions.md": _ALWAYS},
        ("Be kind in reviews.",),
        (),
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
        ("Cite the spec.",),
        ("Type every function.",),
        id="copilot-rule-and-compile-only",
    ),
    pytest.param(
        "[copilot, codex]",
        frozenset({"vscode", "agents"}),
        "copilot",
        {".apm/instructions/py.instructions.md": _PY},
        ("Type every function.",),
        (),
        id="mixed-team-never-omits",
    ),
]


@pytest.mark.parametrize(
    ("targets", "compile_target", "family", "sources", "kept", "omitted"), _SHAPES
)
def test_agents_md_bytes_do_not_depend_on_install_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    targets: str,
    compile_target: object,
    family: str,
    sources: dict[str, str],
    kept: tuple[str, ...],
    omitted: tuple[str, ...],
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
    for line in omitted:
        assert line not in text, text


def test_an_undeclared_project_keeps_instructions_install_never_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No apm.yml targets: (target from --target or folder detection): install may never
    deliver a rule there, so compile keeps the instruction in AGENTS.md."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = _project(tmp_path / "p", None, {".apm/instructions/py.instructions.md": _PY})

    text = b"".join(_compiled(root, "copilot").values()).decode("utf-8")

    assert "Type every function." in text, text
