"""Prune writes each row's depth from its recorded parent, never a guessed one (#6421).

PROMISE: P-OWN-orphan-package-selection -- a row whose recorded parent
identity is shared by several lock rows (a legacy repo-url parent of remote
subdirectory packages) keeps its depth: the parent is ambiguous, and a row
must never resolve to itself.
"""

from __future__ import annotations

import random
import sys

import pytest

from apm_cli.commands.prune import _depths_from_recorded_parents
from apm_cli.deps.lockfile import LockedDependency, LockFile

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-orphan-package-selection")]


def _lock(*rows: LockedDependency) -> LockFile:
    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


def test_a_shared_legacy_parent_identity_keeps_the_recorded_depth() -> None:
    lock = _lock(
        LockedDependency(repo_url="acme/mono", virtual_path="skills/a", is_virtual=True, depth=1),
        LockedDependency(
            repo_url="acme/mono",
            virtual_path="skills/b",
            is_virtual=True,
            depth=2,
            resolved_by="acme/mono",
        ),
    )

    _depths_from_recorded_parents(lock)

    assert [row.depth for row in lock.dependencies.values()] == [1, 2]


def test_a_unique_legacy_parent_identity_still_corrects_the_depth() -> None:
    lock = _lock(
        LockedDependency(repo_url="acme/top", depth=1),
        LockedDependency(repo_url="acme/child", depth=3, resolved_by="acme/top"),
    )

    _depths_from_recorded_parents(lock)

    assert lock.dependencies["acme/child"].depth == 2


def _local(index: int, parent: int | None, depth: int = 1) -> LockedDependency:
    """``p<index>``, a local row recorded under ``p<parent>`` (direct when None)."""
    if parent is None:
        return LockedDependency(
            repo_url=f"_local/p{index}", source="local", local_path=f"./vendor/p{index}"
        )
    return LockedDependency(
        repo_url=f"_local/p{index}",
        source="local",
        depth=depth,
        resolved_by=f"_local/p{parent}",
        declaring_parent="./vendor/p0" if parent == 0 else f"local:vendor/p{parent}",
        local_path=f"../p{index}",
        anchored_local_path=f"vendor/p{index}",
    )


def _chain(length: int) -> LockFile:
    """p0 direct, then p<i> under p<i-1>, every depth recorded wrong (1).

    The deepest row comes first, so the walk starts at the bottom of the chain.
    """
    return _lock(*(_local(i, i - 1) for i in range(length - 1, 0, -1)), _local(0, None))


def test_a_chain_deeper_than_the_recursion_limit_gets_its_depths() -> None:
    """#6484: the recompute walks iteratively, so a deep chain never overflows the stack."""
    length = sys.getrecursionlimit() + 200
    lock = _chain(length)

    try:
        _depths_from_recorded_parents(lock)
    except RecursionError:
        pytest.fail(f"the depth recompute overflowed the stack on a {length}-row chain")

    depths = {row.repo_url: row.depth or 1 for row in lock.dependencies.values()}
    assert [depths[f"_local/p{i}"] for i in range(length)] == list(range(1, length + 1))


def _reference_depths(lockfile: LockFile) -> None:
    """The recursive recompute #6421 shipped: the depths #6484 must keep exactly."""
    from apm_cli.commands.uninstall.local_reanchor import _declaring_identity
    from apm_cli.deps.lockfile import lockfile_parent_identity
    from apm_cli.deps.reachability import parent_identity_counts

    rows = list(lockfile.dependencies.values())
    declaring = {_declaring_identity(row): row for row in rows}
    shared = parent_identity_counts(lockfile)
    resolving = {
        identity: row
        for row in rows
        if shared[identity := lockfile_parent_identity(row, lockfile.replacements)] == 1
    }
    settled: dict[int, int] = {}

    def depth_of(row, trail: frozenset[int]) -> int:
        if id(row) in settled:
            return settled[id(row)]
        parent = declaring.get(row.declaring_parent) if row.declaring_parent else None
        if parent is None and row.resolved_by is not None:
            parent = resolving.get(row.resolved_by)
        if parent is None or parent is row or id(parent) in trail:
            depth = row.depth or 1
        else:
            depth = depth_of(parent, trail | {id(row)}) + 1
            if row.depth != depth:
                row.depth = depth
        settled[id(row)] = depth
        return depth

    for row in rows:
        depth_of(row, frozenset())


def _wide(seed: int) -> list[tuple[int, int | None, int]]:
    """A wide random forest with a few cycles and dangling parents: (index, parent, depth)."""
    rng = random.Random(seed)  # noqa: S311 -- reproducible test graphs
    size = 400
    spec = [(i, None, 1) for i in range(8)]
    for i in range(8, size):
        parent = rng.randrange(size + 20)  # past size: a parent with no lock row
        spec.append((i, parent if parent != i else None, rng.randrange(1, 6)))
    return spec


@pytest.mark.parametrize("seed", range(5))
def test_a_wide_graph_keeps_exactly_the_recursive_depths(seed: int) -> None:
    """#6484: the iterative walk writes the depths the recursive one wrote, cycles included."""
    locks = [
        _lock(*(_local(i, parent, depth) for i, parent, depth in _wide(seed))) for _ in range(2)
    ]

    _reference_depths(locks[0])
    _depths_from_recorded_parents(locks[1])

    assert [row.depth for row in locks[1].dependencies.values()] == [
        row.depth for row in locks[0].dependencies.values()
    ]


class _CountedRow(LockedDependency):
    """A lock row that counts reads of its recorded parent (the recompute's lookup key)."""

    reads = 0

    @property
    def declaring_parent(self) -> str | None:
        type(self).reads += 1
        return self._declaring_parent

    @declaring_parent.setter
    def declaring_parent(self, value: str | None) -> None:
        self._declaring_parent = value


@pytest.mark.parametrize("length", [50, 1500])
def test_the_recompute_looks_up_each_rows_parent_once(length: int) -> None:
    """#6484 count budget: one parent lookup per row, whatever the depth (linear)."""
    rows = []
    for row in _chain(length).dependencies.values():
        counted = _CountedRow(repo_url=row.repo_url, source="local")
        counted.__dict__.update({k: v for k, v in row.__dict__.items() if k != "declaring_parent"})
        counted.declaring_parent = row.declaring_parent
        rows.append(counted)
    lock = _lock(*rows)
    _CountedRow.reads = 0

    _depths_from_recorded_parents(lock)

    assert _CountedRow.reads == length
