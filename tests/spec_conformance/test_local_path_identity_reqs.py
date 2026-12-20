"""OpenAPM req-mf-016: one local path spelled two ways is one local-path entry (#4731)."""

from __future__ import annotations

from pathlib import Path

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


def _pruned_lock(child: str, *, extra: str = "", replacements: bool = False):
    """A lock prune left behind: p0 at ./vendor/a/p0 survives, p1 at ./vendor/p1
    (p2's first declarer) is gone, and *child* holds p2's remaining fields."""
    from apm_cli.deps.lockfile import LockFile

    return LockFile.from_yaml(
        "lockfile_version: '4'\n"
        + ("replacements: []\n" if replacements else "")
        + "dependencies:\n"
        "- repo_url: _local/p0\n  source: local\n  local_path: ./vendor/a/p0\n"
        f"{extra}- repo_url: _local/p2\n  source: local\n  anchored_local_path: vendor/p2\n"
        f"  declaring_parent: ./vendor/p1\n{child}"
    )


def _p2(lock):
    (row,) = [row for row in lock.dependencies.values() if row.repo_url == "_local/p2"]
    return row


def _recomputed_anchor(lock, row, root: Path) -> Path:
    """The directory the recorded declaring_parent and local_path name: the parent
    row's own directory (its local_path from the root), or the root without one."""
    base = (
        root
        if row.declaring_parent is None
        else root / lock.dependencies[row.declaring_parent].local_path
    )
    return (base / row.local_path).resolve()


@pytest.mark.req("req-mf-016")
def test_a_pruned_lock_records_a_declaring_parent_that_names_a_row(tmp_path: Path):
    """req-mf-016 (h), writer duty (#7048): declaring_parent names the lock key of the
    local package that declared the entry, and that package's directory plus local_path
    recompute anchored_local_path. After prune removes the first declarer (./vendor/p1),
    the row names the surviving one at another depth (./vendor/a/p0), found by its repo
    URL or, with root replacements, by its lock key, and local_path is spelled from it;
    with only the root manifest left the field is dropped and local_path is spelled
    from the root. An ambiguous resolved_by and a present parent are left alone."""
    from apm_cli.deps.path_anchoring import repoint_stale_declaring_parents

    for package in ("vendor/a/p0", "vendor/p2", "other/p0"):
        (tmp_path / package).mkdir(parents=True)
    root = tmp_path.resolve()
    by_url = _pruned_lock("  resolved_by: _local/p0\n  local_path: ../p2\n")
    by_key = _pruned_lock("  resolved_by: ./vendor/a/p0\n  local_path: ../p2\n", replacements=True)
    rooted = _pruned_lock("  local_path: ../p2\n")
    twin = "- repo_url: _local/p0\n  source: local\n  local_path: ./other/p0\n"
    ambiguous = _pruned_lock("  resolved_by: _local/p0\n  local_path: ../p2\n", extra=twin)
    kept_lock = _pruned_lock("  resolved_by: _local/p0\n  local_path: ../../p2\n")
    _p2(kept_lock).declaring_parent = "./vendor/a/p0"

    for lock in (by_url, by_key, rooted, ambiguous, kept_lock):
        repoint_stale_declaring_parents(lock, tmp_path)

    recorded = [
        (_p2(lock).declaring_parent, _p2(lock).local_path)
        for lock in (by_url, by_key, rooted, ambiguous, kept_lock)
    ]
    assert recorded == [
        ("./vendor/a/p0", "../../p2"),
        ("./vendor/a/p0", "../../p2"),
        (None, "./vendor/p2"),
        ("./vendor/p1", "../p2"),
        ("./vendor/a/p0", "../../p2"),
    ]
    for lock in (by_url, by_key, rooted, kept_lock):
        assert _recomputed_anchor(lock, _p2(lock), root) == root / "vendor" / "p2"
        assert "local:vendor/p2" in lock.dependencies
