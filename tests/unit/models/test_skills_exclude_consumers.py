"""Consumers of an exclude-mode ``NodeSelection`` never read it as "every skill" (#3203, PR #7045)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.apm_resolver import _with_node_selection
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.reachability import _records_as_locked
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.subsets import EdgeSelection, merge_edge_selections
from apm_cli.personal.plan import _Package, _selected_roots

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]

_GIT = "https://github.com/acme/skills.git"


def _ref(exclude: list[str]) -> DependencyReference:
    return DependencyReference.parse_from_dict(
        {"git": _GIT, "ref": "v1", "skills": {"exclude": exclude}}
    )


def _node(exclude: list[str]):
    return merge_edge_selections([EdgeSelection.from_dependency(_ref(exclude))])


def test_an_exclude_node_does_not_answer_with_a_skill_subset() -> None:
    node = _node(["lint"])
    with pytest.raises(ValueError, match="exclude"):
        node.skill_subset  # noqa: B018
    with pytest.raises(ValueError, match="exclude"):
        node.lock_selection()


def test_the_resolver_keeps_an_exclusion_and_its_resolved_skills() -> None:
    ref = _ref(["lint"])
    ref.skill_subset = ["build", "review"]
    merged = _with_node_selection(ref, _node(["lint"]))
    assert merged.skill_exclude == ["lint"]
    assert merged.skill_subset == ["build", "review"]


def _walk(edges):
    return SimpleNamespace(edge_selections={"k": tuple(edges)})


def test_a_survivor_with_the_same_exclusion_is_recorded_as_locked() -> None:
    row = LockedDependency(
        repo_url="acme/skills", skill_exclude=["lint"], skill_subset=["build", "review"]
    )
    edge = EdgeSelection.from_dependency(_ref(["lint"]))
    assert _records_as_locked(_walk([edge]), "k", row) is True


def test_a_survivor_with_another_exclusion_is_not_recorded_as_locked() -> None:
    row = LockedDependency(
        repo_url="acme/skills", skill_exclude=["lint"], skill_subset=["build", "review"]
    )
    edge = EdgeSelection.from_dependency(_ref(["build"]))
    assert _records_as_locked(_walk([edge]), "k", row) is False


def test_the_personal_plan_leaves_an_excluded_skill_out(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    folders = []
    for name in ("build", "lint", "review"):
        folder = root / ".apm" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n", "utf-8")
        folders.append((name, folder))
    ref = _ref(["lint"])
    pkg = _Package(
        source="acme/skills", ref=ref, root=root, edges=[EdgeSelection.from_dependency(ref)]
    )
    problems: list[str] = []
    placed = _selected_roots(pkg, folders, [("claude", ".claude/skills")], problems)
    assert problems == []
    assert {folder.name: bool(chosen) for folder, chosen in placed.items()} == {
        "build": True,
        "lint": False,
        "review": True,
    }
