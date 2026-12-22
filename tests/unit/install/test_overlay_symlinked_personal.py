"""#7633: a personal harness whose deploy root is a symlink never fails the team install."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.target_detection import TargetSplit
from apm_cli.install.harness_overlay import SOURCE_FLAG, SOURCE_HOME, withhold_symlinked_personal

pytestmark = [pytest.mark.component, pytest.mark.promise("P-TEAM-T6")]


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)


def _ctx(
    root: Path, source: str = SOURCE_HOME, personal: str = "claude", legacy: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        project_root=root,
        personal_targets=(personal,),
        legacy_skill_paths=legacy,
        personal_source=source,
        target_split=TargetSplit(
            declared=("agent-skills",),
            team=("agent-skills",),
            outside=(),
            source="apm.yml",
            mode="declared",
        ),
        targets=[],
        logger=_Logger(),
    )


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_symlinked_skills_folder_withholds_only_the_personal_harness(tmp_path: Path) -> None:
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "skills").symlink_to("../.agents/skills")
    ctx = _ctx(tmp_path)

    assert withhold_symlinked_personal(ctx) == ("claude",)
    assert ctx.personal_targets == ()
    assert len(ctx.logger.warnings) == 1
    assert ".claude/skills" in ctx.logger.warnings[0]
    assert "remove claude from your personal targets" in ctx.logger.warnings[0]


def test_regular_skills_folder_keeps_the_personal_harness(tmp_path: Path) -> None:
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    ctx = _ctx(tmp_path)

    assert withhold_symlinked_personal(ctx) == ()
    assert ctx.personal_targets == ("claude",)
    assert ctx.logger.warnings == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_harness_named_by_flag_is_not_withheld(tmp_path: Path) -> None:
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "skills").symlink_to("../.agents/skills")
    ctx = _ctx(tmp_path, source=SOURCE_FLAG)

    assert withhold_symlinked_personal(ctx) == ()
    assert ctx.personal_targets == ("claude",)


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_legacy_skill_paths_resolve_the_personal_skills_root(tmp_path: Path) -> None:
    # With --legacy-skill-paths copilot skills land in .github/skills, not
    # the converged .agents/skills the team owns.
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "skills").symlink_to("../.agents/skills")
    ctx = _ctx(tmp_path, personal="copilot", legacy=True)

    assert withhold_symlinked_personal(ctx) == ("copilot",)
    assert ".github/skills" in ctx.logger.warnings[0]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_prefix_of_a_team_root_is_not_a_verified_team_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Personal root sits under a team root by prefix only; the symlink itself
    # is below every path the team deploys into, so it is not the team's refusal.
    from apm_cli.install import harness_overlay

    roots = {"agent-skills": (".agents",), "claude": (".agents/skills",)}
    monkeypatch.setattr(harness_overlay, "_deploy_roots", lambda name, **kw: roots[name])
    (tmp_path / ".elsewhere").mkdir()
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "skills").symlink_to("../.elsewhere")
    ctx = _ctx(tmp_path)

    assert withhold_symlinked_personal(ctx) == ("claude",)
