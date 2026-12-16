"""The generated-graph oracle signs only a real re-key as #5238 (#5126).

PROMISE: P-OWN-orphan-package-selection -- the convergence oracle that guards
``apm prune`` reports a depth or dev-status drift on an alias-spelled row as a
failure; only a changed lock identity carries the #5238 known-failure
signature (source: #5126 scope record).
"""

from __future__ import annotations

import pytest

from tests.integration.test_prune_generated_local_graphs import (
    _depth_breaks,
    _depth_only_diff,
    _follower_drift,
    _full_rows,
    _graph_rows_of,
    _rekey_verdict,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-orphan-package-selection")]


@pytest.mark.parametrize(("field", "value"), [("depth", 3), ("is_dev", True)])
def test_a_metadata_drift_on_an_alias_row_is_not_signed_as_a_rekey(field: str, value) -> None:
    """Only an identity change carries the #5238 signature; depth or is_dev drift fails."""
    row = {
        "repo_url": "_local/f",
        "depth": 2,
        "is_dev": None,
        "resolved_by": "_local/z",
        "declaring_parent": "local:vendor/z",
        "local_path": "../f-link",
        "anchored_local_path": "vendor/f",
    }
    settled = {"f": row, "z": {**row, "repo_url": "_local/z", "resolved_by": None}}
    drifted = {**settled, "f": {**row, field: value}}
    renamed = {**settled, "f": {**row, "repo_url": "_local/f-link"}}

    assert "install re-keyed" not in _rekey_verdict(1, settled, drifted, {"f"})
    assert f"'{field}'" in _rekey_verdict(1, settled, drifted, {"f"})
    assert "install re-keyed" in _rekey_verdict(1, settled, renamed, {"f"})
    assert _rekey_verdict(1, settled, settled, {"f"}) == "converged"


_MAIN_LOCK = b"""lockfile_version: '1'
dependencies:
- repo_url: _local/p2
  name: p2
  local_path: ./vendor/p2
- repo_url: _local/p5-link
  name: p5
  depth: 3
  resolved_by: _local/p2
  declaring_parent: ./vendor/p2
  local_path: ../p5-link
  anchored_local_path: vendor/p5
- repo_url: _local/p7
  name: p7
  depth: 2
  resolved_by: _local/p2
  declaring_parent: ./vendor/p2
  local_path: ../p7
  anchored_local_path: vendor/p7
"""


@pytest.mark.parametrize(
    ("old", "new", "accepted"),
    [
        pytest.param(b"  depth: 3\n", b"  depth: 2\n", True, id="corrects-the-wrong-depth"),
        pytest.param(
            b"  depth: 2\n  resolved_by: _local/p2\n  declaring_parent: ./vendor/p2\n  local_path: ../p7",
            b"  depth: 3\n  resolved_by: _local/p2\n  declaring_parent: ./vendor/p2\n  local_path: ../p7",
            False,
            id="moves-a-consistent-depth",
        ),
        pytest.param(
            b"  depth: 3\n  resolved_by: _local/p2",
            b"  depth: 2\n  resolved_by: _local/p7",
            False,
            id="changes-a-parent",
        ),
    ],
)
def test_depth_only_diff_accepts_only_a_corrected_depth(
    old: bytes, new: bytes, accepted: bool
) -> None:
    """#6421: prune's lock may differ from main's only in a depth main wrote wrong."""
    fixed = _MAIN_LOCK.replace(old, new, 1)

    assert fixed != _MAIN_LOCK
    assert (_depth_only_diff(1, _MAIN_LOCK, fixed) is None) is accepted


def _legacy_lock(*rows):
    from apm_cli.deps.lockfile import LockFile

    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


def _lock_rows(lock) -> list[dict]:
    import yaml

    return list(yaml.safe_load(lock.to_yaml())["dependencies"])


def test_an_ambiguous_legacy_parent_keeps_its_depth_and_passes_the_invariant() -> None:
    """#6421: prune and the oracle both leave a row whose parent identity is shared."""
    from apm_cli.commands.prune import _depths_from_recorded_parents
    from apm_cli.deps.lockfile import LockedDependency

    lock = _legacy_lock(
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

    assert [row.get("depth") or 1 for row in _lock_rows(lock)] == [1, 2]
    assert _depth_breaks(_lock_rows(lock)) == []


def test_a_unique_legacy_parent_is_checked_and_recomputed() -> None:
    """#6421: the same lock with a unique parent is caught by the oracle and corrected by prune."""
    from apm_cli.commands.prune import _depths_from_recorded_parents
    from apm_cli.deps.lockfile import LockedDependency

    lock = _legacy_lock(
        LockedDependency(repo_url="acme/mono", virtual_path="skills/a", is_virtual=True, depth=1),
        LockedDependency(repo_url="acme/child", depth=3, resolved_by="acme/mono"),
    )
    assert len(_depth_breaks(_lock_rows(lock))) == 1

    _depths_from_recorded_parents(lock)

    assert [row.get("depth") or 1 for row in _lock_rows(lock)] == [1, 2]
    assert _depth_breaks(_lock_rows(lock)) == []


def test_a_follower_left_on_its_parents_old_identity_is_drift() -> None:
    """A re-keyed parent (``_local/p2-link`` -> ``_local/p2``) whose follower still
    names the old identity is drift, even though the follower's own resolved_by did
    not change; a follower that moved with its parent, or whose parent kept its
    identity, is not."""
    settled = {
        "p2": {"repo_url": "_local/p2-link"},
        "p3": {"resolved_by": "_local/p2-link"},
    }
    stale = {"p2": {"repo_url": "_local/p2"}, "p3": {"resolved_by": "_local/p2-link"}}
    moved = {"p2": {"repo_url": "_local/p2"}, "p3": {"resolved_by": "_local/p2"}}

    assert _follower_drift(settled, stale, {"p3": "p2"}) == [
        "p3: resolved_by _local/p2-link -> _local/p2-link, not p2's _local/p2"
    ]
    assert _follower_drift(settled, moved, {"p3": "p2"}) == []
    assert _follower_drift(settled, settled, {"p3": "p2"}) == []


def test_the_unchanged_rows_control_compares_every_field_of_a_row() -> None:
    """The negative control sees a change in any field of a row, not only the graph
    metadata; only the edited manifest's content hash is install's to update."""
    row = {"name": "p4", "repo_url": "_local/p4", "version": "1.0.0", "content_hash": "a"}
    edited = {"name": "p1", "repo_url": "_local/p1", "content_hash": "old"}
    before = {"dependencies": [row, edited]}
    after = {"dependencies": [{**row, "version": "2.0.0"}, {**edited, "content_hash": "new"}]}

    assert _graph_rows_of(after) == _graph_rows_of(before)
    assert _full_rows(after, "p1") != _full_rows(before, "p1")
    after["dependencies"][0]["version"] = "1.0.0"
    assert _full_rows(after, "p1") == _full_rows(before, "p1")
