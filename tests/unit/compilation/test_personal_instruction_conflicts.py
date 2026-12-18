"""The personal-harness render names the instruction it skips, as the team compile does (#7024).

With ``targets: []`` a personal-only ``apm compile --target claude`` renders
CLAUDE.local.md through personal_instructions, not AgentsCompiler.compile, so the
same-name reporter must run there too, and once per run when both writers run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.compilation import personal_instructions
from apm_cli.compilation.instruction_conflicts import dropped_instruction_lines
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.primitives.discovery import discover_primitives_with_dependencies

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-claude-agents-md-instruction-routing"),
]

_LINE = (
    "first/dep and second/dep both ship an instruction named 'guard'; kept first/dep's "
    "(declared first), skipped second/dep's. Rename one of the instruction files."
)


def _project(root: Path) -> Path:
    (root / "apm.yml").write_text(
        "name: team\nversion: 1.0.0\ntargets: []\n"
        "dependencies:\n  apm:\n    - first/dep\n    - second/dep\n",
        encoding="utf-8",
    )
    for owner, body in (("first", "Guard all files."), ("second", "Guard Python files.")):
        folder = root / "apm_modules" / owner / "dep" / ".apm" / "instructions"
        folder.mkdir(parents=True)
        (folder / "guard.instructions.md").write_text(
            f'---\napplyTo: "**"\ndescription: {owner} guard\n---\n{body}\n', encoding="utf-8"
        )
    return root


def _render(root: Path, warned: list[str]) -> str:
    return personal_instructions._render(
        root,
        local_only=False,
        exclude=(),
        resolve_links=False,
        with_constitution=False,
        warn=warned.append,
    )


def test_the_personal_render_names_the_instruction_it_skips(tmp_path: Path) -> None:
    root = _project(tmp_path)
    warned: list[str] = []

    with invocation_scope():
        section = _render(root, warned)

    assert "Guard all files." in section, section
    assert "Guard Python files." not in section, section
    assert warned == [_LINE], warned


def test_a_run_that_compiles_for_the_team_too_names_it_once(tmp_path: Path) -> None:
    root = _project(tmp_path)
    warned: list[str] = []

    with invocation_scope():
        team = dropped_instruction_lines(discover_primitives_with_dependencies(str(root)))
        _render(root, warned)

    assert team == [_LINE], team
    assert warned == [], warned
