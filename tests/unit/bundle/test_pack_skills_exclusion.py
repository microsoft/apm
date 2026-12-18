"""``pack`` honors an exclusion that deployed no skill, and nothing else (#3203, PR #7045)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.bundle.plugin_exporter import _cache_would_contribute_primitives
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.models.dependency.subsets import SKILL_SELECT_NONE

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _cache(tmp_path: Path, *, agent: bool = False) -> Path:
    skill = tmp_path / ".apm" / "skills" / "lint"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: lint\ndescription: d\n---\nx\n", encoding="ascii")
    if agent:
        (tmp_path / ".apm" / "agents").mkdir()
        (tmp_path / ".apm" / "agents" / "a.agent.md").write_text("a\n", encoding="ascii")
    return tmp_path


def _dep(**fields) -> LockedDependency:
    return LockedDependency(repo_url="acme/skills", resolved_ref="v1", **fields)


def test_an_excluded_only_skills_cache_is_not_a_provenance_gap(tmp_path: Path) -> None:
    dep = _dep(skill_exclude=["lint"], skill_subset=[SKILL_SELECT_NONE])
    assert _cache_would_contribute_primitives(_cache(tmp_path), dep) is False


def test_an_unexcluded_skills_cache_still_is(tmp_path: Path) -> None:
    assert _cache_would_contribute_primitives(_cache(tmp_path), _dep()) is True


def test_another_unattested_primitive_still_is_even_with_every_skill_excluded(
    tmp_path: Path,
) -> None:
    dep = _dep(skill_exclude=["lint"], skill_subset=[SKILL_SELECT_NONE])
    assert _cache_would_contribute_primitives(_cache(tmp_path, agent=True), dep) is True
