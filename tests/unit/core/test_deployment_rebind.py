"""A rebind to the lock's new owner retires the old owner's receipt history (#6846).

PROMISE: after a receipt follows a moved package (or a pulled lock claim) to the
lock's owner, only the current receipt and lock hash can authorize an overwrite;
hashes written under the old owner never become a baseline again.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_rebind import rebind_to_lock
from apm_cli.core.deployment_state import DeploymentRecord
from apm_cli.core.receipt_history import ReceiptHistory
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def test_a_rebind_retires_the_old_owners_receipt_history(tmp_path: Path) -> None:
    path = tmp_path / "SKILL.md"
    path.write_bytes(b"an earlier render\n")
    earlier = compute_file_hash(path)
    record = DeploymentRecord(
        SimpleNamespace(target="claude"), ("old",), "old", "sha256:" + "a" * 64
    )
    session = SimpleNamespace(
        _valid_owners=frozenset({"new"}),
        _records={"k": record},
        _claims={},
        _bindings={"k": ["old", "sig:v"]},
        _migrated={},
        _dirty=False,
        _claim_signature=lambda value: f"sig:{value}",
        _history=ReceiptHistory({"k": [earlier]}),
    )
    assert session._history.earlier_write("k", path) == earlier  # the old owner's write

    rebound = rebind_to_lock(session, "k", "v", record, [SimpleNamespace(active_owner="new")])

    assert rebound and session._records["k"].active_owner == "new"
    assert session._history.earlier_write("k", path) is None
    assert session._history.payload(["k"]) == {}
