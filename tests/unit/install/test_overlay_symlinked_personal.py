"""#7633: a personal harness whose deploy root is a symlink never fails the team install."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.target_detection import TargetSplit
from apm_cli.install.harness_overlay import SOURCE_FLAG, SOURCE_HOME, withhold_symlinked_personal

pytestmark = pytest.mark.unit


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)


def _ctx(root: Path, source: str = SOURCE_HOME) -> SimpleNamespace:
    return SimpleNamespace(
        project_root=root,
        personal_targets=("claude",),
        personal_source=source,
        target_split=TargetSplit(
            declared=("agent-skills",), team=("agent-skills",), outside=(), source="apm.yml",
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
    assert "apm targets remove claude --local" in ctx.logger.warnings[0]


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
