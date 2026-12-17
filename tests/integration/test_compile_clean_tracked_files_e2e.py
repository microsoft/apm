"""Installed CLI: ``apm compile --clean`` keeps an edited AGENTS.md the team committed (#6975).

The team compiles, edits the generated ``team/AGENTS.md`` by hand and commits it,
then drops the instruction that produced it. ``--clean`` must not delete a file
git tracks that is no longer APM's unmodified output: it is kept and named with
its manual remedy. The component cells in test_compile_clean_tracked_files.py
cover the personal compile and the unmodified-output deletion.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, output, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]


def test_clean_keeps_an_edited_agents_md_the_team_committed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scenario = Scenario.create(tmp_path, apm_binary_path)
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [codex]\n")
    instruction = project / ".apm/instructions/team.instructions.md"
    write(instruction, '---\ndescription: team\napplyTo: "team/**"\n---\nReview the team folder.\n')
    write(project / "team/notes.txt", "notes\n")
    scenario.run("compile", cwd=project)
    agents_md = project / "team" / "AGENTS.md"
    agents_md.write_text(
        agents_md.read_text(encoding="utf-8") + "Our own note.\n", encoding="utf-8"
    )
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "team"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=project,
            check=True,
            capture_output=True,
            env=scenario.env,
        )
    before = agents_md.read_bytes()
    instruction.unlink()

    cleaned = output(scenario.run("compile", "--clean", cwd=project))

    assert agents_md.read_bytes() == before, cleaned
    assert "Kept team/AGENTS.md: git tracks it" in cleaned, cleaned
    assert "Run 'git rm team/AGENTS.md'" in cleaned, cleaned
