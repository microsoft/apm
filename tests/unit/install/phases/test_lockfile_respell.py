"""Which lock rows a re-spelled package takes over (#7831)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.drift import build_download_ref
from apm_cli.install.phases.lockfile_respell import (
    _rename_rows,
    respelled_keys,
    respelled_rows_readable,
)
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


def test_every_obsolete_spelling_is_renamed_beside_the_current_row() -> None:
    lock = _lock(
        *(
            LockedDependency(repo_url=name, host=GHES)
            for name in ("Acme/Skills", "acme/skills", "ACME/Skills")
        )
    )
    ref = DependencyReference.parse("acme/skills")
    new = ref.get_unique_key()
    assert respelled_keys(lock, [ref], {new}) == {
        f"{GHES}/Acme/Skills": new,
        f"{GHES}/ACME/Skills": new,
    }


def test_the_same_repository_on_another_host_keeps_its_row() -> None:
    lock = _lock(
        LockedDependency(repo_url="Acme/Skills", host=GHES),
        LockedDependency(repo_url="acme/skills", host=GHES),
        LockedDependency(repo_url="Acme/Skills", host="other.corp.test"),
    )
    ref = DependencyReference.parse("acme/skills")
    new = ref.get_unique_key()
    renames = respelled_keys(lock, [ref], {new, "other.corp.test/Acme/Skills"})
    _rename_rows(lock, renames, {new: "acme/skills"})
    assert set(lock.dependencies) == {new, "other.corp.test/Acme/Skills"}


def test_a_renamed_row_is_found_by_its_own_key() -> None:
    """A replay of the locked source looks the row up by the key it derives."""
    commit = "a" * 40
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES, resolved_commit=commit))
    new = f"{GHES}/acme/skills"
    _rename_rows(lock, {f"{GHES}/Acme/Skills": new}, {new: "acme/skills"})
    row = lock.dependencies[new]
    assert row.get_unique_key() == new
    replayed = build_download_ref(
        row.to_dependency_ref(), lock, update_refs=False, ref_changed=False, require_locked=True
    )
    assert replayed.reference == commit


@pytest.mark.parametrize("shared", [False, True], ids=["one-parent", "path-on-another-host"])
def test_a_child_follows_its_renamed_parent_unless_the_path_is_ambiguous(shared: bool) -> None:
    rows = [
        LockedDependency(repo_url="Acme/Skills", host=GHES),
        LockedDependency(repo_url="Acme/Child", host=GHES, resolved_by="Acme/Skills"),
    ]
    if shared:
        rows.append(LockedDependency(repo_url="Acme/Skills", host="other.corp.test"))
    lock = _lock(*rows)
    new = f"{GHES}/acme/skills"
    _rename_rows(lock, {f"{GHES}/Acme/Skills": new}, {new: "acme/skills"})
    child = lock.dependencies[f"{GHES}/Acme/Child"]
    assert child.resolved_by == ("Acme/Skills" if shared else "acme/skills")


def test_obsolete_rows_leave_their_file_claims_to_the_kept_row() -> None:
    lock = _lock(
        LockedDependency(
            repo_url="Acme/Skills",
            host=GHES,
            deployed_files=["a.md", "old.md"],
            deployed_file_hashes={"a.md": "sha256:1", "old.md": "sha256:2"},
        ),
        LockedDependency(
            repo_url="acme/skills",
            host=GHES,
            deployed_files=["a.md"],
            deployed_file_hashes={"a.md": "sha256:3"},
        ),
    )
    new = f"{GHES}/acme/skills"
    _rename_rows(lock, {f"{GHES}/Acme/Skills": new}, {new: "acme/skills"})
    assert set(lock.dependencies) == {new}
    row = lock.dependencies[new]
    assert sorted(row.deployed_files) == ["a.md", "old.md"]
    assert row.deployed_file_hashes == {"a.md": "sha256:3", "old.md": "sha256:2"}
    assert {record.owners for record in lock.deployment_ledger.records.values()} == {(new,)}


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


def _resolving(lock: LockFile, *only: str, declared: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(
        existing_lockfile=lock,
        only_packages=list(only),
        all_apm_deps=[DependencyReference.parse(name) for name in declared or only],
    )


def test_the_old_row_answers_for_the_new_spelling_only_while_resolving() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES, resolved_commit="a" * 40))
    new = f"{GHES}/acme/skills"
    with pytest.raises(RuntimeError), respelled_rows_readable(_resolving(lock, "acme/skills")):
        assert lock.get_dependency(new).resolved_commit == "a" * 40
        assert set(lock.dependencies) == {f"{GHES}/Acme/Skills"}
        raise RuntimeError("resolution failed")
    assert lock.get_dependency(new) is None
    assert type(lock.dependencies) is dict


def test_a_spelling_apm_yml_still_declares_does_not_answer_for_another() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES))
    ctx = _resolving(lock, "acme/skills", declared=("Acme/Skills", "acme/skills"))
    with respelled_rows_readable(ctx):
        assert lock.get_dependency(f"{GHES}/acme/skills") is None
        assert lock.get_dependency(f"{GHES}/Acme/Skills") is not None


@pytest.mark.parametrize("names", [("Acme/Skills", "ACME/Skills"), ("ACME/Skills", "Acme/Skills")])
def test_obsolete_rows_that_disagree_are_refused_in_any_order(names: tuple[str, str]) -> None:
    pins = {"Acme/Skills": "a" * 40, "ACME/Skills": "b" * 40}
    lock = _lock(
        *(LockedDependency(repo_url=name, host=GHES, resolved_commit=pins[name]) for name in names)
    )
    ref = DependencyReference.parse("acme/skills")
    new = ref.get_unique_key()
    with respelled_rows_readable(_resolving(lock, "acme/skills")):
        assert lock.get_dependency(new) is None
    with pytest.raises(RuntimeError, match=f"{new} matches {GHES}/ACME/Skills and {GHES}/Acme"):
        respelled_keys(lock, [ref], {new})


def test_a_full_install_reads_rows_by_their_own_key() -> None:
    lock = _lock(LockedDependency(repo_url="Acme/Skills", host=GHES))
    with respelled_rows_readable(_resolving(lock)):
        assert lock.get_dependency(f"{GHES}/acme/skills") is None


def test_the_row_under_the_current_spelling_answers_first() -> None:
    lock = _lock(
        LockedDependency(repo_url="Acme/Skills", host=GHES, resolved_commit="a" * 40),
        LockedDependency(repo_url="acme/skills", host=GHES, resolved_commit="b" * 40),
    )
    with respelled_rows_readable(_resolving(lock, "acme/skills")):
        assert lock.get_dependency(f"{GHES}/acme/skills").resolved_commit == "b" * 40


@pytest.mark.parametrize(
    ("row", "key"),
    [
        ({"repo_url": "Acme/Skills", "host": "gitlab.corp.test"}, "gitlab.corp.test/acme/skills"),
        ({"repo_url": "Acme/Skills", "host": GHES}, "other.corp.test/acme/skills"),
        (
            {
                "repo_url": "Acme/Skills",
                "host": GHES,
                "is_virtual": True,
                "virtual_path": "skills/Lint",
            },
            f"{GHES}/acme/skills/skills/lint",
        ),
    ],
    ids=["casing-counts-on-this-host", "another-host", "another-virtual-path"],
)
def test_another_package_never_answers(row: dict, key: str) -> None:
    lock = _lock(LockedDependency(**row))
    with respelled_rows_readable(_resolving(lock, key)):
        assert lock.get_dependency(key) is None


def test_a_virtual_package_is_found_under_its_new_repository_spelling() -> None:
    lock = _lock(
        LockedDependency(
            repo_url="Acme/Skills", host=GHES, is_virtual=True, virtual_path="skills/Lint"
        )
    )
    with respelled_rows_readable(_resolving(lock, "acme/skills")):
        assert lock.get_dependency(f"{GHES}/acme/skills/skills/Lint") is not None
