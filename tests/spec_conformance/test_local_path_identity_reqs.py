"""OpenAPM req-mf-016: one local path spelled two ways is one local-path entry (#4731)."""

from __future__ import annotations

import pytest

from apm_cli.deps.local_identity import root_local_dirs, transitive_local_identity
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-mf-016")]


@pytest.mark.req("req-mf-016")
def test_consumer_recognises_two_relative_spellings_of_one_local_path(tmp_path):
    """#4731: ``./packages/lib`` (root) and ``../lib`` (sibling) are one local-path entry."""
    root_entry = DependencyReference.parse("./packages/lib")
    sibling_entry = DependencyReference.parse("../lib")
    assert root_entry.is_local and sibling_entry.is_local

    edge = transitive_local_identity(
        sibling_entry,
        declaring_parent="_local/sib",
        anchored=(tmp_path / "packages" / "sib" / "../lib").resolve(),
        root=tmp_path,
        root_local_dirs=root_local_dirs([root_entry], tmp_path),
    )

    assert edge.get_unique_key() == root_entry.get_unique_key()


@pytest.mark.req("req-mf-016")
def test_consumer_recognises_absolute_local_paths_at_project_scope():
    """In the consumer's own apm.yml only, absolute and home-relative entries are
    recognised as local-path entries, and parsing them at project scope does not
    refuse them. Nothing here covers a path a declared dependency names."""
    for entry in ("/abs/pkg", "~/pkg"):
        assert DependencyReference.is_local_path(entry), entry
        dependency = DependencyReference.parse(entry)
        assert dependency.is_local and dependency.local_path == entry


def _pruned_lock(child: str, extra: str = ""):
    from apm_cli.deps.lockfile import LockFile

    return LockFile.from_yaml(
        "lockfile_version: '4'\ndependencies:\n"
        "- repo_url: _local/p0\n  source: local\n  local_path: ./vendor/p0\n"
        f"{extra}- repo_url: _local/p2\n  source: local\n{child}"
    )


@pytest.mark.req("req-mf-016")
def test_a_pruned_lock_records_a_declaring_parent_that_names_a_row():
    """req-mf-016 (h), writer duty (#7048): declaring_parent names the lock key of the
    local package that declared the entry. After prune removes that package, the row
    names its surviving declarer (the row resolved_by names), drops the field when only
    the root manifest declares it, and keeps it when resolved_by is ambiguous."""
    from apm_cli.commands.prune import _repoint_stale_declaring_parents

    edge = "  local_path: ../p2\n  anchored_local_path: vendor/p2\n"
    repointed = _pruned_lock(f"  resolved_by: _local/p0\n  declaring_parent: ./vendor/p1\n{edge}")
    rooted = _pruned_lock("  local_path: ./vendor/p2\n  declaring_parent: ./vendor/p1\n")
    twin = "- repo_url: _local/p0\n  source: local\n  local_path: ./other/p0\n"
    ambiguous = _pruned_lock(
        f"  resolved_by: _local/p0\n  declaring_parent: ./vendor/p1\n{edge}", extra=twin
    )
    kept = _pruned_lock(f"  resolved_by: _local/p0\n  declaring_parent: ./vendor/p0\n{edge}")

    for lock in (repointed, rooted, ambiguous, kept):
        _repoint_stale_declaring_parents(lock)

    def parent(lock):
        (row,) = [r for r in lock.dependencies.values() if r.repo_url == "_local/p2"]
        return row.declaring_parent

    assert [parent(lock) for lock in (repointed, rooted, ambiguous, kept)] == [
        "./vendor/p0",
        None,
        "./vendor/p1",
        "./vendor/p0",
    ]
