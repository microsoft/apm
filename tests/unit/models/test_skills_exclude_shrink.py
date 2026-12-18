"""Uninstall keeps a surviving exclusion's resolved selection (#3203, PR #7045)."""

from __future__ import annotations

import pytest

from apm_cli.commands.uninstall.engine import _unchanged_survivor
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.models.dependency.subsets import EdgeSelection, merge_edge_selections

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _locked(**fields) -> LockedDependency:
    return LockedDependency(repo_url="acme/skills", resolved_ref="v1", **fields)


def _node(*excludes):
    return merge_edge_selections(
        EdgeSelection((), None, None, mode="exclude", skill_exclude=tuple(e)) for e in excludes
    )


def test_an_exclusion_survivor_with_the_same_intent_is_unchanged() -> None:
    locked = _locked(skill_exclude=["lint"], skill_subset=["build", "review"])
    assert _unchanged_survivor(locked, _node(["lint"]))


def test_an_exclusion_survivor_whose_intent_moved_is_changed() -> None:
    locked = _locked(skill_exclude=["lint"], skill_subset=["build", "review"])
    assert not _unchanged_survivor(locked, _node(["review"]))


def test_a_positive_survivor_still_compares_its_resolved_selection() -> None:
    locked = _locked(skill_subset=["a", "b"])
    positive = merge_edge_selections([EdgeSelection((), ("a", "b"), None)])
    narrower = merge_edge_selections([EdgeSelection((), ("a",), None)])
    assert _unchanged_survivor(locked, positive)
    assert not _unchanged_survivor(locked, narrower)
