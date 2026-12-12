"""What dependencies.require is judged against: the resolved graph (#5991).

PROMISE: P-OWN-dependency-identity-materialization -- a require entry resolves in the
graph the declared roots reach, never in a lock row no root reaches.
owner: policy/required_graph.py required_presence_graph
"""

from __future__ import annotations

import time

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.required_graph import required_presence_graph

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-dependency-identity-materialization")]


def _row(repo: str, *, parent: str | None = None, depth: int = 1, **fields) -> LockedDependency:
    fields.setdefault("resolved_commit", "a" * 40)
    return LockedDependency(repo_url=repo, depth=depth, resolved_by=parent, **fields)


def _lock(*rows: LockedDependency) -> LockFile:
    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


def _names(graph) -> list[str]:
    return [dep.repo_url for dep in graph]


def test_a_row_counts_only_when_a_declared_root_reaches_it() -> None:
    lock = _lock(
        _row("acme/tier"),
        _row("acme/base", parent="acme/tier", depth=2),
        _row("acme/orphan", parent="acme/gone", depth=2),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/base"]


def test_a_registry_row_without_a_resolved_hash_does_not_count() -> None:
    lock = _lock(
        _row("acme/tier"),
        _row(
            "acme/hashed",
            parent="acme/tier",
            depth=2,
            source="registry",
            resolved_commit=None,
            resolved_hash="sha256:" + "b" * 64,
        ),
        _row("acme/unhashed", parent="acme/tier", depth=2, source="registry", resolved_commit=None),
        _row("acme/uncommitted", parent="acme/tier", depth=2, resolved_commit=None),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/hashed"]


def test_a_repo_path_parent_on_two_hosts_attaches_no_child() -> None:
    """A legacy ``resolved_by`` naming only the repository path is ambiguous when two
    hosts lock that path, so it never grafts a child onto a root on another host."""
    ghes = DependencyReference.parse("ghe.example.com/acme/tier")
    child = _row("acme/base", parent="acme/tier", depth=2)
    both = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" not in _names(required_presence_graph([ghes], lock=both))
    only = _lock(_row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" in _names(required_presence_graph([ghes], lock=only))


def test_a_thousand_row_chain_is_walked_once() -> None:
    rows = [_row("acme/n0")]
    rows += [_row(f"acme/n{i}", parent=f"acme/n{i - 1}", depth=i + 1) for i in range(1, 1000)]
    lock = _lock(*reversed(rows))
    start = time.perf_counter()
    graph = required_presence_graph([DependencyReference.parse("acme/n0")], lock=lock)
    elapsed = time.perf_counter() - start
    assert len(graph) == 1000
    assert elapsed < 1.0, elapsed


def test_a_bare_default_host_parent_key_is_ambiguous_on_a_legacy_lock() -> None:
    """github.com's unique key is the bare path; with a GHES row for the same path, a
    legacy bare ``resolved_by`` proves no parent, so the child does not count."""
    root = DependencyReference.parse("acme/tier")
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" not in _names(required_presence_graph([root], lock=lock))


def test_a_root_without_its_own_row_borrows_no_other_hosts_children() -> None:
    """A declared GHES root with no row of its own never inherits github.com's children."""
    ghes = DependencyReference.parse("ghe.example.com/acme/tier")
    lock = _lock(_row("acme/tier"), _row("acme/base", parent="acme/tier", depth=2))
    assert "acme/base" not in _names(required_presence_graph([ghes], lock=lock))


def test_a_proxy_archive_row_counts_by_its_content_hash() -> None:
    """A registry-proxy row is anchored by ``registry_prefix`` and ``content_hash``."""
    lock = _lock(
        _row("acme/tier"),
        _row(
            "acme/base",
            parent="acme/tier",
            depth=2,
            resolved_commit=None,
            registry_prefix="artifactory/github",
            content_hash="sha256:" + "c" * 64,
        ),
        _row(
            "acme/bare",
            parent="acme/tier",
            depth=2,
            resolved_commit=None,
            registry_prefix="artifactory/github",
        ),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/base"]


def test_an_install_that_resolved_never_reads_the_lock() -> None:
    """The lock still records acme/base under acme/tier, but this run's resolution
    of acme/tier no longer brings it: only the resolution counts."""
    tier = DependencyReference.parse("acme/tier")
    lock = _lock(_row("acme/tier"), _row("acme/base", parent="acme/tier", depth=2))
    graph = required_presence_graph([tier], resolved=[tier], lock=lock)
    assert _names(graph) == ["acme/tier"]
    replay = required_presence_graph([tier], lock=lock)
    assert _names(replay) == ["acme/tier", "acme/base"]


@pytest.mark.parametrize(
    "tier",
    [
        None,
        _row("acme/tier", resolved_commit=None),
        _row("acme/tier", resolved_commit=None, source="registry"),
    ],
    ids=["no-root-row", "root-row-without-commit", "registry-root-without-hash"],
)
def test_a_root_without_a_deployed_row_proves_no_child(tier) -> None:
    """A declared root reaches its locked children only through its own deployed row;
    otherwise a child row is an orphan and never satisfies require (fail closed)."""
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(*(row for row in (tier, child) if row is not None))
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier"]
    deployed = _lock(_row("acme/tier"), child)
    control = required_presence_graph([DependencyReference.parse("acme/tier")], lock=deployed)
    assert _names(control) == ["acme/tier", "acme/base"]


def test_two_packages_of_one_repo_on_one_host_are_not_a_host_ambiguity() -> None:
    """Two virtual packages of one repository on one host share a path but not a host
    conflict: a legacy repo-path ``resolved_by`` still names that host's parent, so the
    lock graph keeps the child the install's resolution keeps (I3)."""
    pkg_a = LockedDependency(
        repo_url="acme/mono", virtual_path="pkgs/a", is_virtual=True, resolved_commit="a" * 40
    )
    pkg_b = LockedDependency(
        repo_url="acme/mono", virtual_path="pkgs/b", is_virtual=True, resolved_commit="a" * 40
    )
    child = _row("acme/base", parent="acme/mono", depth=2)
    lock = _lock(pkg_a, pkg_b, child)
    graph = required_presence_graph([DependencyReference.parse("acme/mono/pkgs/a")], lock=lock)
    assert "acme/base" in _names(graph)


def test_exact_parent_keys_follow_the_lock_discriminator() -> None:
    """A lock written under a ``replace:`` block (even an empty one) records exact parent
    keys; a parent key equal to a bare path is then exact, not a cross-host alias."""
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    lock.replacements = []
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert "acme/base" in _names(graph)
    lock.replacements = None
    legacy = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert "acme/base" not in _names(legacy)


@pytest.mark.parametrize(
    "replacements",
    [[], [{"for": {"git": "https://github.com/acme/other"}, "with": {"path": "../other"}}]],
    ids=["empty-replace-block", "replace-rules"],
)
def test_an_exact_keys_lock_lends_no_bare_path_across_hosts(replacements) -> None:
    """In an exact-keys lock a bare ``resolved_by`` names only the default-host parent, so
    a GHES root never adopts the github.com row's child; the github.com root does."""
    child = _row("acme/secret-child", parent="acme/x", depth=2)
    ghes = _row("acme/x", host="ghe.corp")
    lock = _lock(_row("acme/x"), ghes, child)
    lock.replacements = replacements
    graph = required_presence_graph([DependencyReference.parse("ghe.corp/acme/x")], lock=lock)
    assert "acme/secret-child" not in _names(graph)
    control = required_presence_graph([DependencyReference.parse("acme/x")], lock=lock)
    assert "acme/secret-child" in _names(control)
