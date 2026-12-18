"""Upgrading to generated-file marking never dirties an existing project (0.42 blocker).

PROMISE: P-DOC-gitattributes-generated-marking -- APM writes the repository-root
``.gitattributes`` block only when it creates the project's first lock, or when
``# apm: generated-marking on`` opts the repository in; an existing block is kept
fresh (source: #3207, Regent ruling A on #6355).
CELL: OP=install SRC=local PRIM=skill SCOPE=project LOCK=written-by-0.41.0 TGT=claude
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.lifecycle.world.builder import _quiet_git_maintenance
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

# The last release before generated-file marking shipped.
PRODUCER = "0.41.0"
_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_MANIFEST = "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n"
_IDENTITY = ("-c", "user.name=apm", "-c", "user.email=apm@example.invalid")


def _git(project: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *_IDENTITY, "-c", "commit.gpgsign=false", *args],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _project(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "env", base_env=dict(os.environ))
    _quiet_git_maintenance(Path(isolated.subprocess_env()["GIT_CONFIG_GLOBAL"]))
    project = isolated.work_root / "project"
    (project / "packages" / "review").mkdir(parents=True)
    (project / ".claude").mkdir()
    (project / "packages" / "review" / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    (project / "apm.yml").write_text(_MANIFEST, encoding="utf-8")
    (project / "CLAUDE.md").write_text("# Team\n", encoding="utf-8")
    _git(project, "init", "-q")
    return project, {**isolated.subprocess_env(), "APM_E2E_TESTS": "1"}


def _install(command: tuple[str, ...], project: Path, env: dict[str, str]):
    result = ApmLifecycleRunner(command, timeout_seconds=600).run(
        ("install",), cwd=project, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def test_an_upgraded_project_gets_no_gitattributes_write(tmp_path: Path) -> None:
    """0.41.0 installed and committed; this build's install changes no file."""
    project, env = _project(tmp_path)
    _install(producer_engine(PRODUCER).command, project, env)
    assert (project / "apm.lock.yaml").is_file()
    assert (project / ".claude" / "skills" / "review" / "SKILL.md").is_file()
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "installed with 0.41.0")

    result = _install(candidate_engine().command, project, env)

    output = result.stdout + result.stderr
    assert not (project / ".gitattributes").exists(), output
    assert _git(project, "status", "--porcelain") == "", output
    hints = [line for line in output.splitlines() if "generated-marking" in line]
    assert len(hints) <= 1, hints


@pytest.mark.parametrize("ci", [False, True], ids=["dev", "ci"])
def test_a_new_project_is_still_marked(tmp_path: Path, ci: bool) -> None:
    """Negative control: this build creating the first lock writes the block for the
    team's generated files. The committed CLAUDE.md makes claude the team (D2), in a
    developer's clone and in CI alike."""
    project, env = _project(tmp_path)
    _git(project, "add", "CLAUDE.md")
    _git(project, "commit", "-q", "-m", "team harness")
    env = {k: v for k, v in env.items() if k not in ("CI", "GITHUB_ACTIONS")}
    if ci:
        env["CI"] = "true"

    result = _install(candidate_engine().command, project, env)

    attributes = (project / ".gitattributes").read_text(encoding="utf-8")
    assert attributes.startswith("# BEGIN apm generated files: /\n"), attributes
    assert "/.claude/skills/review/SKILL.md linguist-generated" in attributes
    assert "generated-marking off" in result.stdout + result.stderr


def test_a_personal_only_first_install_writes_no_mark(tmp_path: Path) -> None:
    """[dev-personal-only] (QL): the mark is written iff the run deploys the team's
    (committable) generated files. An untracked .claude/ only, outside CI: the skill
    deploys as Bob's personal file, git excludes it, and no .gitattributes is written."""
    project, env = _project(tmp_path)
    env = {k: v for k, v in env.items() if k not in ("CI", "GITHUB_ACTIONS")}

    result = _install(candidate_engine().command, project, env)

    output = result.stdout + result.stderr
    assert (project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), output
    assert not (project / ".gitattributes").exists(), output
    exclude = (project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/.claude/skills/review/SKILL.md" in exclude.splitlines(), exclude


def test_ci_with_no_team_deploys_nothing_and_writes_no_mark(tmp_path: Path) -> None:
    """Contract row (QL D3/D4 under D2, targets.md:71-74): CI, a new project, and only
    an untracked .claude/ (no team): nothing deploys, so no .gitattributes is written.
    Old (RC3): the untracked folder deployed as the team's and was marked."""
    project, env = _project(tmp_path)
    env = {**{k: v for k, v in env.items() if k not in ("CI", "GITHUB_ACTIONS")}, "CI": "true"}

    result = _install(candidate_engine().command, project, env)

    assert not (project / ".gitattributes").exists(), result.stdout + result.stderr
    assert not (project / ".claude" / "skills").exists(), result.stdout + result.stderr
