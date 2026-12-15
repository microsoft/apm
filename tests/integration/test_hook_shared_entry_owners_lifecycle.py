"""A record of a package no lockfile records never takes a user's twin (R163b).

PROMISE: P-LAW-ownership.preserve_unowned -- the owner-multiplicity family
(test_hook_owner_multiplicity_lifecycle.py) proves each live owner's identical
record proves its own copy. A record whose owner no lockfile read by the command
records (stale, or written by hand) proves nothing beside a live owner's, so it never
takes a user's twin.
CELL: OP=uninstall PRIM=hook(merged) SCOPE=project TGT=_MERGE_HOOK_TARGETS
OWNERS={1 live + 1 unrecorded, listed first} + a user twin.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from tests.integration.test_hook_duplicate_record_lifecycle import (
    _add_twin,
    _deployed,
    _entries,
    _text,
)
from tests.integration.test_hook_unproven_entry_notice_lifecycle import _Scoped

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_a_record_of_a_package_no_lockfile_records_never_takes_the_user_twin(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R163b: an identical record whose owner no lockfile records, listed before the
    installed package's own, proves nothing: uninstall removes only the package's
    entry and the user's byte-identical twin stays."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    event, entry = _deployed(cell)
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    for records in sidecar.values():
        if isinstance(records, list):
            records[:0] = [{**r, "_apm_source": "other-pkg"} for r in records if "p.sh" in str(r)]
    cell.sidecar.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    _add_twin(cell, event, entry)
    assert _entries(cell).count((event, entry)) == 2

    result = cell.apm("uninstall", cell.spec)

    assert result.returncode == 0, _text(result)
    left = [pair for pair in _entries(cell) if "p.sh" in pair[1]]
    assert left == [(event, entry)], left
