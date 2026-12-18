"""``--frozen`` compares the declared exclusion with the locked one (#3203, PR #7045)."""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.frozen_selection import _changed_selections, frozen_selection_changes
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_GIT = "https://github.com/acme/skills.git"


def _declared(**skills: object) -> DependencyReference:
    return DependencyReference.parse_from_dict({"git": _GIT, "ref": "v1", **skills})


def _lock(**fields: object) -> LockFile:
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/skills", resolved_ref="v1", **fields))
    return lock


def _changes(dep: DependencyReference, lock: LockFile) -> list[str]:
    return frozen_selection_changes([dep], lock)


def test_an_unchanged_exclusion_is_not_a_change() -> None:
    lock = _lock(skill_exclude=["lint"], skill_subset=["build", "review"])
    assert _changes(_declared(skills={"exclude": ["lint"]}), lock) == []


@pytest.mark.parametrize(
    "declared",
    [
        {"exclude": ["review"]},
        {"exclude": ["lint", "review"]},
        {"exclude": []},
        ["build", "review"],
    ],
)
def test_a_different_intent_with_the_same_or_other_resolution_is_a_change(declared) -> None:
    lock = _lock(skill_exclude=["lint"], skill_subset=["build", "review"])
    assert _changes(_declared(skills=declared), lock), declared


def test_absent_and_empty_exclusion_are_distinct_intents() -> None:
    empty = _lock(skill_exclude=[], skill_subset=[])
    assert _changes(_declared(skills={"exclude": []}), empty) == []
    assert _changes(_declared(), empty), "an omitted skills: is not exclude: []"
    absent = _lock()
    assert _changes(_declared(), absent) == []
    assert _changes(_declared(skills={"exclude": []}), absent)


def test_the_candidate_lock_comparison_sees_a_changed_exclusion() -> None:
    committed = _lock(skill_exclude=["lint"], skill_subset=["build", "review"])
    narrower = _lock(skill_exclude=["lint", "review"], skill_subset=["build"])
    other_intent = _lock(skill_exclude=["build"], skill_subset=["build", "review"])
    assert _changed_selections(committed, narrower)
    assert _changed_selections(committed, other_intent), "same resolved set, other intent"
    assert _changed_selections(committed, committed) == {}
