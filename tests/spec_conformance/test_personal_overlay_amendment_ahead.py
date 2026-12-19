"""Amendment-ahead pin for proposed 0.1.94, the personal harness overlay (#6608).

Ruling R-AHEAD: these cells assert what only the proposed amendment allows,
so they carry no v0.1 req marker. CONFORMANCE reports req-tg-001 partial
until the cut adopts 0.1.94.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.target_detection import TargetSplit
from apm_cli.install.harness_overlay import (
    SOURCE_HOME,
    PersonalChoice,
    detected_choice,
    personal_targets,
)
from tests.spec_conformance._manifest import EDITORS_DRAFT_PATH, V01_SPEC_PATH

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def _home_with_claude(tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    return home, project


def test_v01_still_forbids_augmenting_detection_and_the_draft_proposes_0194() -> None:
    spec = " ".join(V01_SPEC_PATH.read_text(encoding="utf-8").split())
    draft = EDITORS_DRAFT_PATH.read_text(encoding="utf-8")

    assert "no other filesystem signal MAY substitute for, or augment" in spec
    assert "personal target" not in spec
    assert "### 0.1.94 (proposed): personal harness overlay" in draft


def test_a_home_harness_folder_selects_a_personal_target_beside_a_team_set(
    tmp_path: Path,
) -> None:
    """The shipped deviation: a home folder, not a registered predicate, adds a harness."""
    home, project = _home_with_claude(tmp_path)
    choice = detected_choice(project, env={}, home=home, probe_untracked=False)
    team = TargetSplit(("copilot",), ("copilot",), (), "apm.yml", mode="declared")

    assert choice == PersonalChoice(("claude",), SOURCE_HOME)
    assert personal_targets(team, choice).harnesses == ("claude",)


def test_without_a_team_set_nothing_is_personal(tmp_path: Path) -> None:
    home, project = _home_with_claude(tmp_path)
    choice = detected_choice(project, env={}, home=home, probe_untracked=False)
    legacy = TargetSplit(None, ("copilot",), (), "detected", mode="legacy")

    assert personal_targets(legacy, choice).harnesses == ()


def test_a_team_harness_never_turns_personal(tmp_path: Path) -> None:
    home, project = _home_with_claude(tmp_path)
    choice = detected_choice(project, env={}, home=home, probe_untracked=False)
    team = TargetSplit(("claude",), ("claude",), (), "apm.yml", mode="declared")

    assert personal_targets(team, choice).harnesses == ()
