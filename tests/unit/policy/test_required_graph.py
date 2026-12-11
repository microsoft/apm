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
