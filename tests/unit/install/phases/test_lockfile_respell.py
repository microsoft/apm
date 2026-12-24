"""Which lock rows a re-spelled package takes over (#7831)."""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.phases.lockfile_respell import respelled_keys
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-reference.distinct_declarations_distinct_slots"),
]

GHES = "ghes.corp.test"


def _lock(*rows: LockedDependency) -> LockFile:
    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


@pytest.fixture(autouse=True)
def _enterprise_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_HOST", GHES)


def test_the_old_spelling_is_renamed() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES))
    ref = DependencyReference.parse("acme/skills")
    new = ref.get_unique_key()
    assert new == f"{GHES}/acme/skills"
    assert respelled_keys(lock, [ref], {new}) == {f"{GHES}/Acme/Skills": new}


def test_a_spelling_the_graph_still_holds_stays() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES))
    ref = DependencyReference.parse("acme/skills")
    declared = {ref.get_unique_key(), f"{GHES}/Acme/Skills"}
    assert respelled_keys(lock, [ref], declared) == {}


def test_an_existing_row_under_the_new_spelling_is_left_alone() -> None:
    lock = _lock(LockedDependency(repo_url="acme/skills", host=GHES))
    ref = DependencyReference.parse("acme/skills")
    assert respelled_keys(lock, [ref], {ref.get_unique_key()}) == {}


@pytest.mark.parametrize(
    "row",
    [
        LockedDependency(repo_url="Acme/Other", host=GHES),
        LockedDependency(repo_url="Acme/Skills", host="gitlab.corp.test"),
        LockedDependency(
            repo_url="Acme/Skills", host=GHES, virtual_path="tools/lint", is_virtual=True
        ),
    ],
    ids=["another-repository", "another-host", "another-path"],
)
def test_another_package_is_never_renamed(row: LockedDependency) -> None:
    ref = DependencyReference.parse("acme/skills")
    assert respelled_keys(_lock(row), [ref], {ref.get_unique_key()}) == {}


def test_a_host_where_casing_counts_keeps_both_packages() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host="gitlab.corp.test"))
    ref = DependencyReference.parse("gitlab.corp.test/acme/skills")
    assert respelled_keys(lock, [ref], {ref.get_unique_key()}) == {}
