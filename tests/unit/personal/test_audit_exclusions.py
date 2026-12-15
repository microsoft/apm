"""Audit leaves out exactly this checkout's personal copies, never a team file (#6490)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.personal.store import (
    STATE_APPLIED,
    AppliedProfile,
    AppliedSkill,
    Checkout,
    Record,
    audit_exclusions,
    write_record,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-personal-skill-selection")]

_MINE = ".claude/skills/my-a/SKILL.md"
_SHARED = ".claude/skills/my-b/SKILL.md"


def _recorded(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    checkout = Checkout(
        project=Path(os.path.realpath(project)), git_dir=Path(os.path.realpath(project / ".git"))
    )
    applied = AppliedProfile(
        state=STATE_APPLIED,
        skills={"my-a": AppliedSkill(source="/x/pa", dirs={".claude/skills/my-a": ["claude"]})},
        files={_MINE: "sha256:aa", _SHARED: "sha256:bb"},
    )
    write_record(checkout, Record(profiles={"mine": applied}))
    return project


def test_a_team_claimed_path_is_never_excluded(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    excluded, unreadable = audit_exclusions(project, {_SHARED})
    assert excluded == frozenset({_MINE})
    assert unreadable is False


def test_exclusions_are_exact_paths(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    excluded, _unreadable = audit_exclusions(project, set())
    assert excluded == frozenset({_MINE, _SHARED})
    assert ".claude/skills/my-a" not in excluded


def test_an_unreadable_record_excludes_nothing(tmp_path: Path) -> None:
    project = _recorded(tmp_path)
    (project / ".git" / "apm" / "personal-skills.json").write_text("{", encoding="ascii")
    assert audit_exclusions(project, set()) == (frozenset(), True)
