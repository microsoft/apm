"""``apm compile --clean`` deletes a tracked AGENTS.md only when APM owns it unchanged (#6975).

The orphan scan is the one owner that claims a stale APM-generated AGENTS.md for
deletion. A personal compile (a harness apm.yml ``targets:`` does not declare)
never claims a file git tracks. A team compile may: only APM's unmodified output,
and the removal is named for review in git. An edited tracked file is kept and
named with its manual remedy.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_KEPT = (
    "Kept team/AGENTS.md: git tracks it, so compile never deletes it. "
    "Run 'git rm team/AGENTS.md' if the team no longer needs it."
)


def _git(project: Path, *args: str) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=project,
        check=True,
        capture_output=True,
        env=env,
    )


def _compile(project: Path, *, clean: bool):
    result = AgentsCompiler(str(project)).compile(
        CompilationConfig(target="codex", clean_orphaned=clean, resolve_links=False)
    )
    assert result.success, result.errors
    return result


@pytest.mark.parametrize(
    ("team", "edited", "deleted"),
    [
        pytest.param("[codex]", False, True, id="team-unmodified-output-deleted"),
        pytest.param("[codex]", True, False, id="team-edited-kept"),
        pytest.param("[claude]", False, False, id="personal-never-deletes-tracked"),
        pytest.param("[]", False, True, id="empty-team-unmodified-output-deleted"),
    ],
)
def test_clean_deletes_a_tracked_agents_md_only_when_apm_owns_it_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, team: str, edited: bool, deleted: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    instruction = project / ".apm" / "instructions" / "team.instructions.md"
    instruction.parent.mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [codex]\n", encoding="utf-8"
    )
    instruction.write_text(
        '---\ndescription: team\napplyTo: "team/**"\n---\nReview the team folder.\n',
        encoding="utf-8",
    )
    (project / "team").mkdir()
    (project / "team" / "notes.txt").write_text("notes\n", encoding="utf-8")
    _compile(project, clean=False)
    agents_md = project / "team" / "AGENTS.md"
    assert "Review the team folder." in agents_md.read_text(encoding="utf-8")
    if edited:
        agents_md.write_text(
            agents_md.read_text(encoding="utf-8") + "Our own note.\n", encoding="utf-8"
        )
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "team")
    before = agents_md.read_bytes()
    instruction.unlink()
    (project / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\ntargets: {team}\n", encoding="utf-8"
    )

    result = _compile(project, clean=True)

    assert agents_md.exists() is not deleted, result.warnings
    if not deleted:
        assert agents_md.read_bytes() == before
    assert (_KEPT in result.warnings) is not deleted, result.warnings
