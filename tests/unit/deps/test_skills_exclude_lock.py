"""Lock round-trip of ``skills: {exclude}`` and tolerance of locks without it (#3203)."""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency
from apm_cli.models.dependency.subsets import SKILL_SELECT_NONE

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _row(**fields) -> LockedDependency:
    return LockedDependency(repo_url="acme/skills", resolved_ref="v1", **fields)


def test_old_lock_row_without_skill_exclude_round_trips_unchanged() -> None:
    row = LockedDependency.from_dict({"repo_url": "acme/skills", "skill_subset": ["a", "b"]})
    assert row.skill_exclude is None
    assert "skill_exclude" not in row.to_dict()
    assert row.to_dict()["skill_subset"] == ["a", "b"]
    assert row.to_dependency_ref().skill_exclude is None


def test_exclusion_intent_and_resolved_set_round_trip() -> None:
    row = _row(skill_exclude=["lint"], skill_subset=["build", "review"])
    again = LockedDependency.from_dict(row.to_dict())
    assert again.skill_exclude == ["lint"] and again.skill_subset == ["build", "review"]


def test_empty_exclusion_is_recorded_distinct_from_unset() -> None:
    data = _row(skill_exclude=[]).to_dict()
    assert data["skill_exclude"] == []
    assert LockedDependency.from_dict(data).skill_exclude == []


def test_deliberate_zero_replays_as_the_explicit_none_selection() -> None:
    row = _row(skill_exclude=["a", "b"], skill_subset=[SKILL_SELECT_NONE])
    assert row.to_dependency_ref().skill_subset == [SKILL_SELECT_NONE]
    assert row.to_dict()["skill_exclude"] == ["a", "b"]


def test_a_row_with_an_exclusion_and_no_kept_list_is_invalid_not_a_zero() -> None:
    """The writer emits the explicit sentinel; an empty list is an unresolved exclusion (#7045)."""
    row = _row(skill_exclude=["a", "b"], skill_subset=[])
    with pytest.raises(ValueError, match="skills exclusion"):
        row.to_dependency_ref()
    with pytest.raises(ValueError, match="skills exclusion"):
        row.selection()


def test_an_unresolved_exclusion_is_never_written_to_the_lock() -> None:
    from apm_cli.models.dependency.reference import DependencyReference

    ref = DependencyReference(repo_url="acme/bundle", skill_exclude=["a"])
    with pytest.raises(ValueError, match="skills exclusion"):
        LockedDependency.from_dependency_ref(ref, 1, None, None)


def test_a_lock_without_the_field_never_reads_as_zero() -> None:
    assert _row().to_dependency_ref().skill_subset is None


def test_pack_filters_deployed_skills_by_the_resolved_subset_of_an_exclusion() -> None:
    from apm_cli.bundle.plugin_exporter import _plugin_rel_for_deployed_path
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens

    row = _row(
        skill_exclude=["lint"],
        skill_subset=["build", "review"],
        deployed_files=[
            ".claude/skills/build/SKILL.md",
            ".claude/skills/lint/SKILL.md",
            ".claude/skills/review/SKILL.md",
        ],
    )
    tokens = skill_subset_filter_tokens(row.skill_subset)
    kept = [p for p in row.deployed_files if _plugin_rel_for_deployed_path(p, tokens) is not None]
    assert kept == [".claude/skills/build/SKILL.md", ".claude/skills/review/SKILL.md"]


def test_deliberate_zero_is_written_so_an_older_reader_refuses_instead_of_widening() -> None:
    """An exclusion that removed every skill keeps a name no older APM can match (#7045 review)."""
    from apm_cli.models.dependency.reference import DependencyReference

    ref = DependencyReference(
        repo_url="acme/bundle", skill_exclude=["a", "b"], skill_subset=[SKILL_SELECT_NONE]
    )
    written = LockedDependency.from_dependency_ref(ref, 1, None, None).to_dict()
    assert written["skill_exclude"] == ["a", "b"]
    assert written["skill_subset"] == [SKILL_SELECT_NONE]
    replayed = LockedDependency.from_dict(written)
    assert replayed.to_dependency_ref().skill_subset == [SKILL_SELECT_NONE]
    assert replayed.selection().skill_subset == (SKILL_SELECT_NONE,)
