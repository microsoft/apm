"""An undeclared project's AGENTS.md follows its inferred team, never local folders (#6981).

A project without ``targets:`` decides its AGENTS.md by the team set git shares
(the committed lock plus git-tracked harness markers, ``core/team_inference``;
INT record 7831882433). Two clones of one commit with different untracked
personal harness folders, or a personal ``--target``, compile byte-equal
AGENTS.md; a committed harness marker changes it the same way on every clone.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-claude-agents-md-instruction-routing"),
]

_PY = '---\ndescription: py\napplyTo: "**/*.py"\n---\nType every function.\n'
_COMPILE_ONLY = '---\ndescription: docs\napplyTo: "docs/**"\n---\nCite the spec.\n'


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
    # No detached `git maintenance run --auto` after a commit: the clones copy origin's
    # .git, and a background maintenance writing it mid-copy tore a clone (N6, xdist).
    quiet = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")
    subprocess.run(
        ["git", *identity, *quiet, *args], cwd=root, env=env, check=True, capture_output=True
    )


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


def _compile(root: Path, flag: str | None) -> Path:
    """Run a plain compile (or ``--target flag``) as the CLI resolves its target."""
    from apm_cli.commands.compile.cli import _resolve_effective_target

    target = _resolve_effective_target(flag, root)[0]
    result = AgentsCompiler(str(root)).compile(
        CompilationConfig(target=target, resolve_links=False, source_attribution=False)
    )
    assert result.success, result.errors
    return root


def _agents_md_files(root: Path) -> dict[str, str]:
    """Every AGENTS.md under *root*, keyed by its project-relative path."""
    return {p.relative_to(root).as_posix(): p.read_text("utf-8") for p in root.rglob("AGENTS.md")}


def _personal_cursor(root: Path) -> None:
    (root / ".cursor" / "rules").mkdir(parents=True)
    (root / ".cursor" / "rules" / "mine.mdc").write_text("my rule\n", encoding="utf-8")


_PERSONAL = (".git", ".claude", ".codex", ".cursor")


def _clones(tmp_path: Path, tracked: dict[str, str]) -> dict[str, Path]:
    origin = _committed_project(tmp_path / "origin", tracked)
    clones = {}
    personals = (
        ("claude-user", _personal_claude),
        ("codex-user", _personal_codex),
        ("cursor-user", _personal_cursor),
    )
    for name, personal in personals:
        clone = tmp_path / name
        shutil.copytree(origin, clone)
        personal(clone)
        clones[name] = clone
    return clones


def test_undeclared_clones_compile_the_same_agents_md_whatever_their_personal_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same commit, no targets:, different untracked personal harness folders, a personal
    --target, and a clone git cannot read: every compile writes byte-equal AGENTS.md files,
    all instructions kept (the inferred team is empty: no lock, no tracked harness marker;
    the unreadable clone's team is unknown, which compiles the same neutral content)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    clones = _clones(tmp_path, {})

    # A clone git cannot read (INT 7831882433): its team is unknown, so after one warning it
    # compiles the same sources-only AGENTS.md, never one shaped by its own .claude/.
    unreadable = tmp_path / "unreadable-claude-user"
    shutil.copytree(clones["claude-user"], unreadable)
    shutil.rmtree(unreadable / ".git")
    (unreadable / ".git").write_text(f"gitdir: {tmp_path / 'missing-git-dir'}\n", encoding="utf-8")
    clones["unreadable-claude-user"] = unreadable
    compiled = {name: _compile(root, None) for name, root in clones.items()}
    retargeted = tmp_path / "codex-user-target"
    shutil.copytree(clones["codex-user"], retargeted)
    compiled["codex-user --target claude"] = _compile(retargeted, "claude")
    outputs = {name: _agents_md_files(root) for name, root in compiled.items()}

    first = outputs["claude-user"]
    assert all(files == first for files in outputs.values()), {
        name: {path: len(body) for path, body in files.items()} for name, files in outputs.items()
    }
    # Red-team D5: the team, not a personal folder, picks every file compile writes.
    written = {
        name: sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and path.relative_to(root).parts[0] not in _PERSONAL
        )
        for name, root in compiled.items()
        if name != "codex-user --target claude"
    }
    assert len({tuple(files) for files in written.values()}) == 1, written
    text = "".join(first.values())
    for line in ("Src rule.", "Type every function.", "Cite the spec."):
        assert line in text, text


def test_a_committed_team_change_changes_agents_md_the_same_way_on_every_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: a tracked .claude/ puts Claude in the inferred team. AGENTS.md
    then takes Claude's directory placement, identically on both clones."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    before = _compile(_clones(tmp_path / "before", {})["codex-user"], None)
    without = _agents_md_files(before)
    clones = _clones(tmp_path / "after", {".claude/settings.json": "{}\n"})

    compiled = {name: _compile(root, None) for name, root in clones.items()}
    outputs = {name: _agents_md_files(root) for name, root in compiled.items()}

    assert outputs["claude-user"] == outputs["codex-user"], {
        name: {path: len(body) for path, body in files.items()} for name, files in outputs.items()
    }
    assert outputs["codex-user"] != without, sorted(without)
    # Claude's directory placement: the src/** rule sits in exactly src/AGENTS.md.
    placed = (compiled["codex-user"] / "src" / "AGENTS.md").read_text("utf-8")
    assert "Src rule." in placed, placed


def test_outside_git_an_undeclared_project_keeps_the_released_rule_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No known team (outside git): the released single-user behaviour stays. A
    Claude project whose .claude/rules/ already delivers an instruction leaves it out
    of AGENTS.md, as the RC did; the other instructions are kept."""
    from apm_cli.utils.paths import nearest_git_entry

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "solo"
    root.mkdir()
    (root / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    for relative, text in _SHAPED.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    for relative in ("src/a/x.py", "src/b/y.py"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x = 1\n", encoding="utf-8")
    _personal_claude(root)
    assert nearest_git_entry(root.resolve()) is None, "the cell needs a directory outside git"

    _compile(root, None)
    text = "".join(path.read_text("utf-8") for path in root.rglob("AGENTS.md"))

    assert "Type every function." not in text, text
    assert "Src rule." in text, text


def test_an_inferred_claude_team_keeps_agents_md_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7014 omits rule-delivered instructions only for a DECLARED [claude] team. An
    undeclared project whose inferred team is Claude (a tracked .claude/ and a
    committed lock recording the rule) keeps every instruction in AGENTS.md."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    lock = (
        "lockfile_version: '4'\napm_version: 0.42.0\ndependencies: []\n"
        "local_deployed_files:\n- .claude/rules/py.md\n- .claude/rules/srcdir.md\n"
    )
    clones = _clones(tmp_path, {".claude/settings.json": "{}\n", "apm.lock.yaml": lock})

    outputs = {name: _agents_md_files(_compile(root, None)) for name, root in clones.items()}

    assert outputs["claude-user"] == outputs["codex-user"] == outputs["cursor-user"]
    text = "".join(outputs["claude-user"].values())
    for line in ("Src rule.", "Type every function."):
        assert line in text, text
    root_text = (clones["claude-user"] / "AGENTS.md").read_text("utf-8")
    assert "Type every function." in root_text, root_text


_TERSE = '---\ndescription: t\napplyTo: "**"\n---\nBe terse.\n'


@pytest.mark.parametrize(
    ("targets", "sources", "no_dedup", "written"),
    [
        pytest.param("[copilot]", (".github/instructions",), False, False, id="copilot-native"),
        pytest.param(
            "[copilot]",
            (".github/instructions",),
            True,
            True,
            id="copilot-native-force-instructions",
        ),
        pytest.param(
            "[copilot]",
            (".apm/instructions", ".github/instructions"),
            False,
            True,
            id="copilot-deployed-copy",
        ),
        pytest.param(
            "[copilot, codex]",
            (".apm/instructions", ".github/instructions"),
            False,
            True,
            id="copilot-codex",
        ),
        pytest.param(
            "[]", (".apm/instructions", ".github/instructions"), False, True, id="empty-team"
        ),
    ],
)
def test_only_native_copilot_instructions_stay_out_of_a_copilot_only_agents_md(
    tmp_path: Path, targets: str, sources: tuple[str, ...], no_dedup: bool, written: bool
) -> None:
    """QL ruling A (Regent upheld): a Copilot-only AGENTS.md omits an instruction only
    when its source is native .github/instructions/ content, never because install
    deployed a copy there (#6981: the same AGENTS.md whoever compiles), and
    --force-instructions still writes it. A team with another AGENTS.md reader (codex)
    and an empty team keep every instruction."""
    root = tmp_path / "p"
    root.mkdir()
    (root / "apm.yml").write_text(f"name: p\nversion: 1.0.0\ntargets: {targets}\n", "utf-8")
    for folder in sources:
        (root / folder).mkdir(parents=True)
        (root / folder / "terse.instructions.md").write_text(_TERSE, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "team")
    from apm_cli.commands.compile.cli import _resolve_effective_target

    target = _resolve_effective_target(None, root)[0]
    result = AgentsCompiler(str(root)).compile(
        CompilationConfig(
            target=target, resolve_links=False, source_attribution=False, no_dedup=no_dedup
        )
    )

    assert result.success, result.errors
    agents_md = root / "AGENTS.md"
    if written:
        assert "Be terse." in agents_md.read_text(encoding="utf-8"), (targets, sources)
    else:
        assert not agents_md.exists(), agents_md.read_text(encoding="utf-8")
