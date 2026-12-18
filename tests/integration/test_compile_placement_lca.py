"""Compile places a path-scoped instruction at the lowest common ancestor of its
matches, even when that ancestor holds only subdirectories (#7039).

The tree axis: the ancestor holds direct files, holds only subdirectories, is the
file-less parent of two file-less sibling subtrees, or the pattern matches nothing.
Each cell runs the shipped ``apm compile`` and reads which context files carry the
instruction, by value.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-LAW-compile.placement_is_lca_of_matches")]

_RULE = "Keep every skill under ten lines."
_TARGETS = ("codex", "claude", "copilot")


def _write(root: Path, relative: str, text: str = "x\n") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(root: Path, target: str, apply_to: str, files: tuple[str, ...]) -> Path:
    project = root / "project"
    _write(project, "apm.yml", f"name: tree\nversion: 0.1.0\ntargets:\n  - {target}\n")
    _write(
        project,
        ".apm/instructions/scoped.instructions.md",
        f'---\ndescription: scoped rules\napplyTo: "{apply_to}"\n---\n\n# Scoped\n\n- {_RULE}\n',
    )
    for relative in ("apps/README.md", *(f"pkg/{n}/README.md" for n in "abcde"), *files):
        _write(project, relative)
    return project


def _compile(command: tuple[str, ...], project: Path, *flags: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS")}
    for home in ("HOME", "USERPROFILE"):
        env[home] = str(project.parent / "home")
    env["COLUMNS"] = "200"  # the placement table prints each path whole
    return subprocess.run(
        [*command, "compile", "--local-only", *flags],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _carriers(project: Path) -> set[str]:
    """Every generated context file outside .apm that carries the instruction."""
    return {
        path.relative_to(project).as_posix()
        for name in ("AGENTS.md", "CLAUDE.md")
        for path in project.rglob(name)
        if ".apm" not in path.relative_to(project).parts
        and _RULE in path.read_text(encoding="utf-8")
    }


_SKILLS = ("apps/skills/alpha/SKILL.md", "apps/skills/beta/SKILL.md")


@pytest.mark.parametrize("target", _TARGETS)
@pytest.mark.parametrize(
    ("shape", "apply_to", "files", "placed"),
    [
        # #7039: apps/skills holds only subdirectories; apps/ has a README.
        ("subdir-only", "apps/skills/**", _SKILLS, "apps/skills/AGENTS.md"),
        # Control: the same ancestor with a direct file places there today too.
        ("files-at-lca", "apps/skills/**", (*_SKILLS, "apps/skills/README.md"), None),
        # Tie: two file-less sibling subtrees go to their file-less common parent,
        # never to the project root or to one sibling.
        (
            "sibling-tie",
            "apps/web/**",
            ("apps/web/ui/a/x.md", "apps/web/ui/b/x.md", "apps/web/api/c/x.md"),
            "apps/web/AGENTS.md",
        ),
    ],
)
def test_a_scoped_instruction_lands_at_the_common_ancestor_of_its_matches(
    tmp_path: Path,
    apm_engine_command: tuple[str, ...],
    target: str,
    shape: str,
    apply_to: str,
    files: tuple[str, ...],
    placed: str | None,
) -> None:
    project = _project(tmp_path, target, apply_to, files)

    result = _compile(apm_engine_command, project)

    assert result.returncode == 0, result.stdout + result.stderr
    expected = {placed or "apps/skills/AGENTS.md"}
    assert {c for c in _carriers(project) if c.endswith("AGENTS.md")} == expected, (
        shape,
        result.stdout,
    )
    if target == "claude":
        claude = project / Path(next(iter(expected))).parent / "CLAUDE.md"
        assert "@AGENTS.md" in claude.read_text(encoding="utf-8")


def test_a_pattern_that_matches_nothing_still_lands_at_the_root(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """Control: no match falls back to the project root, as before #7039."""
    project = _project(tmp_path, "codex", "nothing/**", _SKILLS)

    result = _compile(apm_engine_command, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _carriers(project) == {"AGENTS.md"}, result.stdout


@pytest.mark.parametrize("target", _TARGETS)
def test_the_placement_table_names_the_common_ancestor_with_its_relevance(
    tmp_path: Path, apm_engine_command: tuple[str, ...], target: str
) -> None:
    """#7039: the placement table names the file-less common ancestor and a non-zero
    relevance. Before the fix claude wrote apps/skills/AGENTS.md while this table said
    apps/AGENTS.md at rel 0%, so only the table showed its wrong placement."""
    project = _project(tmp_path, target, "apps/skills/**", _SKILLS)

    result = _compile(apm_engine_command, project, "--dry-run", "-v")

    assert result.returncode == 0, result.stdout + result.stderr
    rows = re.findall(
        r"^\|\s*apps/skills/\*\*\s*\|[^|]*\|[^|]*\|\s*(\S+)\s*\|\s*rel: (\d+)%",
        result.stdout,
        re.MULTILINE,
    )
    assert rows, result.stdout
    assert {(placement, int(rel) > 0) for placement, rel in rows} == {
        ("apps/skills/AGENTS.md", True)
    }, result.stdout
