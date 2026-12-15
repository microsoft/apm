"""Prune writes each row's depth from its recorded parent, never a guessed one (#6421).

PROMISE: P-OWN-orphan-package-selection -- a row whose recorded parent
identity is shared by several lock rows (a legacy repo-url parent of remote
subdirectory packages) keeps its depth: the parent is ambiguous, and a row
must never resolve to itself.
"""

from __future__ import annotations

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
