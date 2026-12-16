"""File-type rules in a compiled AGENTS.md: headed once, in a covering folder.

PROMISE: AGENTS.md has no file-type scoping, so ``apm compile`` writes each
``applyTo`` instruction once, under a ``## Files matching `<pattern>``` heading,
in the AGENTS.md of the folder its placement optimizer picks to cover every
matching file, and nowhere else (docs reference/cli/compile.md; #5393 closed by
design: portability first). These patterns are concentrated, so the optimizer
picks their closest common folder; ``**/*.md`` spans the tree and goes to the root.
A pattern matching no file goes to the folder it names (``docs/**/*.rst``), or to
the root when global (``**/*.rs``).
Runs the installed CLI. The heading is also how ``claude_agents_md`` reads a
compiled AGENTS.md back (``_section_carries_block``), so writer and reader must agree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.compilation.claude_agents_md import _section_carries_block

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-apply-to-hidden-tool-placement"),
]

# Rule name -> (applyTo, the folder whose AGENTS.md must hold it).
RULES = {
    "py": ("**/*.py", "src"),
    "ts": ("src/web/**/*.ts", "src/web"),
    "go": ("src/api/v1/**/*.go", "src/api/v1"),
    "md": ("**/*.md", "."),
    "dir": ("src/test/**", "src/test"),
    # No matching file: a pattern naming an existing folder goes there, a global one to root.
    "rst": ("docs/**/*.rst", "docs"),
    "rs": ("**/*.rs", "."),
}
FILES = (
    "src/x.py",
    "src/test/t_test.py",
    "src/web/a.ts",
    "src/api/v1/h.go",
    "docs/guide.md",
    "src/web/notes.md",
)


def _sentinel(name: str) -> str:
    return f"FILE-TYPE-RULE-{name} applies only to matching files."


def _sections(agents_md: Path) -> list[tuple[str, str]]:
    """Every rule sentinel occurrence in *agents_md*, with the heading it sits under.

    A list, not a map: a rule repeated under a second heading must stay visible.
    """
    found: list[tuple[str, str]] = []
    heading = ""
    for line in agents_md.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            heading = line
        found += [(name, heading) for name in RULES if _sentinel(name) in line]
    return found


@pytest.mark.parametrize("targets", ["[copilot, claude]", "[codex]", "[claude]"])
def test_each_file_type_rule_is_headed_and_placed_in_its_narrowest_folder(
    tmp_path: Path, apm_binary_path: Path, targets: str
) -> None:
    project = tmp_path / "project"
    for relative in FILES:
        (project / relative).parent.mkdir(parents=True, exist_ok=True)
        (project / relative).write_text("x\n", encoding="utf-8")
    instructions = project / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    for name, (pattern, _folder) in RULES.items():
        (instructions / f"{name}.instructions.md").write_text(
            f'---\ndescription: {name}\napplyTo: "{pattern}"\n---\n\n{_sentinel(name)}\n',
            encoding="utf-8",
        )
    (project / "apm.yml").write_text(
        f"name: placement\nversion: 1.0.0\ntargets: {targets}\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    env = {
        "HOME": str(home),
        "APM_HOME": str(home / ".apm"),
        "PATH": "/usr/bin:/bin",
        "APM_DISABLE_UPDATE_CHECK": "1",
    }

    result = subprocess.run(
        [str(apm_binary_path), "compile"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    placed: dict[str, list[tuple[str, str]]] = {name: [] for name in RULES}
    for agents_md in sorted(project.rglob("AGENTS.md")):
        folder = agents_md.parent.relative_to(project).as_posix()
        for name, heading in _sections(agents_md):
            placed[name].append((folder, heading))
    assert placed == {
        name: [(folder, f"## Files matching `{pattern}`")]
        for name, (pattern, folder) in RULES.items()
    }, placed
    for name, (pattern, folder) in RULES.items():
        compiled = (project / folder / "AGENTS.md").read_text(encoding="utf-8")
        assert _section_carries_block(compiled, pattern, _sentinel(name)), (name, compiled)


def test_a_single_star_rule_is_not_placed_in_a_subfolder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6304: ``src/*.py`` covers files directly in ``src``, never ``src/api/b.py``.

    With only ``src/api/b.py`` present, ``src/*.py`` matches no file and goes to
    the folder it names (``src``); ``src/**/*.py`` still covers ``src/api/b.py``
    and goes to ``src/api``. Nothing else gets an AGENTS.md rule.
    """
    project = tmp_path / "project"
    (project / "src" / "api").mkdir(parents=True)
    (project / "src" / "api" / "b.py").write_text("x\n", encoding="utf-8")
    instructions = project / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    rules = {"SINGLE-STAR-RULE": "src/*.py", "DOUBLE-STAR-RULE": "src/**/*.py"}
    for sentinel, pattern in rules.items():
        (instructions / f"{sentinel.lower()}.instructions.md").write_text(
            f'---\ndescription: {sentinel}\napplyTo: "{pattern}"\n---\n\n{sentinel}\n',
            encoding="utf-8",
        )
    (project / "apm.yml").write_text(
        "name: placement\nversion: 1.0.0\ntargets: [codex]\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    env = {
        "HOME": str(home),
        "APM_HOME": str(home / ".apm"),
        "PATH": "/usr/bin:/bin",
        "APM_DISABLE_UPDATE_CHECK": "1",
    }

    result = subprocess.run(
        [str(apm_binary_path), "compile"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    placed = {
        sentinel: sorted(
            path.parent.relative_to(project).as_posix()
            for path in project.rglob("AGENTS.md")
            if sentinel in path.read_text(encoding="utf-8")
        )
        for sentinel in rules
    }
    assert placed == {"SINGLE-STAR-RULE": ["src"], "DOUBLE-STAR-RULE": ["src/api"]}, placed


def test_a_sole_escaped_comma_pattern_is_placed_like_a_listed_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5939: applyTo ["data/q1,q2.csv"] is stored as the sole pattern data/q1\\,q2.csv;
    the installed compile decodes it, matches the file and places the rule next to it,
    with no "matched no files" warning, exactly as the listed form does."""
    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    (project / "data" / "q1,q2.csv").write_text("q\n", encoding="utf-8")
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
    instructions = project / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "csv.instructions.md").write_text(
        f'---\ndescription: csv\napplyTo: ["data/q1,q2.csv"]\n---\n\n{_sentinel("csv")}\n',
        encoding="utf-8",
    )
    (project / "apm.yml").write_text("name: placement\nversion: 1.0.0\n", encoding="utf-8")
    home = tmp_path / "home"
    env = {
        "HOME": str(home),
        "APM_HOME": str(home / ".apm"),
        "PATH": "/usr/bin:/bin",
        "APM_DISABLE_UPDATE_CHECK": "1",
    }

    result = subprocess.run(
        [str(apm_binary_path), "compile", "--local-only"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "matched no files" not in output, output
    assert _sentinel("csv") in (project / "data" / "AGENTS.md").read_text(encoding="utf-8")
