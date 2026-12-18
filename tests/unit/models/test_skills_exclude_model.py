"""Manifest parsing, round-trip and edge merging of ``skills: {exclude: [...]}`` (#3203)."""

from __future__ import annotations

import pytest

from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.subsets import (
    EdgeSelection,
    SelectionMergeError,
    merge_edge_selections,
    parse_skills_field,
)
from tests.utils.config_cache import config_cache_for

pytestmark = pytest.mark.unit

GIT = "https://github.com/acme/skills.git"


@pytest.fixture(autouse=True)
def _enable_package_registry(monkeypatch):
    import apm_cli.config as _conf

    monkeypatch.setattr(
        _conf, "_config_cache", config_cache_for({"experimental": {"registries": True}})
    )


def _git(skills: object) -> dict:
    return {"git": GIT, "ref": "v1", "skills": skills}


def test_exclude_object_parses_sorted_and_deduplicated() -> None:
    dep = DependencyReference.parse_from_dict(_git({"exclude": ["lint", "build", "lint"]}))
    assert dep.skill_exclude == ["build", "lint"]
    assert dep.skill_subset is None


def test_empty_exclude_is_distinct_from_unset() -> None:
    dep = DependencyReference.parse_from_dict(_git({"exclude": []}))
    assert dep.skill_exclude == []
    assert dep.skill_subset is None


@pytest.mark.parametrize(
    "raw, message",
    [
        ({}, "exactly one key"),
        ({"exclude": ["a"], "include": ["b"]}, "exactly one key"),
        ({"include": ["a"]}, "exactly one key"),
        ({"exclude": "lint"}, "list of skill names"),
        ({"exclude": [""]}, "non-empty string"),
        ({"exclude": [1]}, "non-empty string"),
        ({"exclude": ["*"]}, "'\\*'"),
        ({"exclude": ["../x"]}, "skills/<name>"),
        ("lint", "list of skill names or"),
    ],
)
def test_malformed_exclude_forms_fail(raw: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        DependencyReference.parse_from_dict(_git(raw))


def test_positive_empty_list_stays_invalid() -> None:
    with pytest.raises(ValueError, match="at least one name"):
        DependencyReference.parse_from_dict(_git([]))


def test_positive_list_unchanged() -> None:
    dep = DependencyReference.parse_from_dict(_git(["b", "a"]))
    assert dep.skill_subset == ["a", "b"] and dep.skill_exclude is None


def test_exclude_with_targets_is_refused() -> None:
    entry = {**_git({"exclude": ["lint"]}), "targets": ["claude"]}
    with pytest.raises(ValueError, match="targets"):
        DependencyReference.parse_from_dict(entry)


@pytest.mark.parametrize(
    "entry",
    [
        _git({"exclude": ["lint"]}),
        _git({"exclude": []}),
        {"path": "./pkg", "skills": {"exclude": ["lint"]}},
        {"id": "acme/skills", "version": "1.0.0", "skills": {"exclude": ["lint"]}},
        {
            "git": "http://h.example/acme/s.git",
            "allow_insecure": True,
            "skills": {"exclude": ["x"]},
        },
    ],
)
def test_exclude_round_trips_through_manifest_entry(entry: dict) -> None:
    dep = DependencyReference.parse_from_dict(entry)
    emitted = dep.to_apm_yml_entry()
    assert isinstance(emitted, dict)
    assert emitted["skills"] == {"exclude": dep.skill_exclude}
    again = DependencyReference.parse_from_dict(emitted)
    assert again.skill_exclude == dep.skill_exclude
    assert again.to_apm_yml_entry() == emitted


def test_parse_skills_field_returns_mode_pair() -> None:
    assert parse_skills_field(["b", "a"]) == (["a", "b"], None)
    assert parse_skills_field({"exclude": ["z"]}) == (None, ["z"])


def test_exclude_edge_selection_carries_mode() -> None:
    dep = DependencyReference.parse_from_dict(_git({"exclude": ["lint"]}))
    edge = EdgeSelection.from_dependency(dep)
    assert (edge.mode, edge.skill_exclude, edge.skill_subset) == ("exclude", ("lint",), None)
    node = merge_edge_selections([edge, edge])
    assert node.mode == "exclude" and node.skill_exclude == ("lint",)
    assert node.skill_subset is None


def test_empty_exclude_edge_is_exclude_mode() -> None:
    edge = EdgeSelection.from_dependency(DependencyReference.parse_from_dict(_git({"exclude": []})))
    assert edge.mode == "exclude" and edge.skill_exclude == ()
    assert merge_edge_selections([edge]).skill_exclude == ()


@pytest.mark.parametrize(
    "other",
    [
        EdgeSelection(("org/a",), ("alpha",), None),
        EdgeSelection(("org/a",), None, None),
        EdgeSelection(("org/a",), None, None, mode="exclude", skill_exclude=("other",)),
    ],
)
def test_conflicting_modes_fail_without_precedence(other: EdgeSelection) -> None:
    mine = EdgeSelection((), None, None, mode="exclude", skill_exclude=("lint",))
    for edges in ([mine, other], [other, mine]):
        with pytest.raises(SelectionMergeError, match="exclude"):
            merge_edge_selections(edges)
