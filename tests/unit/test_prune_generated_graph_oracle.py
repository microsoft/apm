"""The generated-graph oracle signs only a real re-key as #5238 (#5126).

PROMISE: P-OWN-orphan-package-selection -- the convergence oracle that guards
``apm prune`` reports a depth or dev-status drift on an alias-spelled row as a
failure; only a changed lock identity carries the #5238 known-failure
signature (source: #5126 scope record).
"""

from __future__ import annotations

import pytest

from tests.integration.test_prune_generated_local_graphs import (
    _DRAWN_FIELDS,
    _depth_breaks,
    _depth_only_diff,
    _drift,
    _Exempt,
    _promoted_subtree,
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


def test_promoted_subtree_mask_never_hides_a_row_outside_it() -> None:
    """Negative control (#6421): only rows beneath a promoted parent-kept survivor are masked."""

    def row(url: str, depth: int | None, parent: str | None) -> dict:
        return {"repo_url": url, "depth": depth, "resolved_by": parent, "declaring_parent": parent}

    settled = {
        "p0": row("_local/p0", None, None),
        "p3": row("_local/p3", 2, "_local/p0"),
        "p4": row("_local/p4", 3, "_local/p3"),
        "p5": row("_local/p5", 2, "_local/p0"),
        "p6": row("_local/p6", 3, "_local/p5"),
    }
    exempt = _Exempt(
        rows=frozenset(),
        rekeyed=frozenset({"p3"}),
        beneath=frozenset(),
        parent_kept=frozenset({"p3"}),
        promoted=frozenset({"p3"}),
    )
    after = {**settled, "p4": {**settled["p4"], "depth": 2}, "p6": {**settled["p6"], "depth": 2}}

    subtree = _promoted_subtree(settled, exempt)
    masked = {name: _DRAWN_FIELDS for name in subtree}

    assert subtree == {"p4"}
    drift = _drift(settled, after, {"p4", "p6"}, masked)
    assert [line.split(":", 1)[0] for line in drift] == ["p6"], drift
    # Without the promotion, nothing is masked and both depth moves are reported.
    unpromoted = _Exempt(
        exempt.rows, exempt.rekeyed, exempt.beneath, parent_kept=exempt.parent_kept
    )
    assert _promoted_subtree(settled, unpromoted) == set()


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
