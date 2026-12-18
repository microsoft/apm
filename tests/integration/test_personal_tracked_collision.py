"""The personal tracked-file keep at BaseIntegrator.check_collision (#6608 F-E).

A personal harness's write never goes over a file git tracks, --force or not; a team
write keeps its own --force semantics. With no invocation scope the guard fails
closed and asks git directly. Real git, real collision owner, nothing patched.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.base_integrator import BaseIntegrator

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def _git_repo_with(tmp_path: Path, rel: str, *, tracked: bool) -> Path:
    import subprocess

    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"]}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# The team's own rule.\n", encoding="utf-8")
    if tracked:
        subprocess.run(["git", "-C", str(tmp_path), "add", rel], check=True, env=env)
    return path


@pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "untracked"])
def test_with_no_invocation_scope_force_never_overwrites_a_tracked_file(
    tmp_path: Path, tracked: bool
) -> None:
    # #6608 QL F-E (1): the personal tracked-file marks live in the invocation memo, so
    # with no scope the guard fails closed: under --force it asks git, keeps a tracked
    # file and names it once. An untracked file is still overwritten (the control).
    from apm_cli.core.invocation_memo import invocation_active
    from apm_cli.utils.diagnostics import DiagnosticCollector

    rel = ".cursor/rules/p.mdc"
    path = _git_repo_with(tmp_path, rel, tracked=tracked)
    diagnostics = DiagnosticCollector()
    assert not invocation_active()

    kept = BaseIntegrator.check_collision(path, rel, set(), True, diagnostics=diagnostics)

    lines = [d.message for d in diagnostics._diagnostics]
    if tracked:
        assert kept is True
        assert len(lines) == 1 and rel in lines[0] and "even with --force" in lines[0]
    else:
        assert kept is False and lines == []


@pytest.mark.parametrize("writer", ["cursor", "copilot", None])
def test_in_a_scope_only_a_personal_writer_keeps_a_marked_file(
    tmp_path: Path, writer: str | None
) -> None:
    # Inside a command the keep belongs to the writer (QL): the personal harness's
    # write keeps the marked file under --force; a team writer (or none) overwrites
    # it as before, and no git probe runs.
    from apm_cli.core.deployment_personal import protect_tracked_personal, writing_for
    from apm_cli.core.invocation_memo import invocation_scope

    rel = ".agents/skills/review/SKILL.md"
    path = _git_repo_with(tmp_path, rel, tracked=True)
    with invocation_scope():
        protect_tracked_personal([rel], ["cursor"])
        if writer is None:
            kept = BaseIntegrator.check_collision(path, rel, set(), True)
            folder = BaseIntegrator.check_collision(
                path.parent, ".agents/skills/review", set(), True
            )
        else:
            with writing_for(writer):
                kept = BaseIntegrator.check_collision(path, rel, set(), True)
                folder = BaseIntegrator.check_collision(
                    path.parent, ".agents/skills/review", set(), True
                )
    assert kept is (writer == "cursor")
    assert folder is (writer == "cursor")  # a skill's folder holding the marked file
