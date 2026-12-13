"""A receipt another user root holds moves to its root-explicit key (#5928, follow-up (c)).

``core/deployment_reanchor.move_to_root_explicit_key`` is the one place a
target-relative receipt key, shared by two user roots of one target, hands the
earlier root's receipt to its absolute key before the new write takes the key.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_reanchor import move_to_root_explicit_key
from apm_cli.core.deployment_state import DeploymentLocator, DeploymentRecord, LocatorKind
from apm_cli.core.receipt_history import ReceiptHistory

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


@pytest.mark.parametrize("explicit_held", [False, True])
def test_another_roots_receipt_moves_to_its_explicit_key_without_overwriting(
    explicit_held: bool,
) -> None:
    """#5928 follow-up (c): a shared target-relative key's receipt moves to its absolute
    key before another user root writes; a receipt already under that key is kept."""

    def record(kind: LocatorKind, value: str, digest: str) -> DeploymentRecord:
        locator = DeploymentLocator(kind, "opencode", value, None, "user")
        return DeploymentRecord(locator, ("pkg",), "pkg", "sha256:" + digest * 64)

    shared = record(LocatorKind.TARGET_RELATIVE, "agents/a.md", "a")
    earlier = "/roots/first/opencode/agents/a.md"
    records = {shared.locator.key: shared}
    if explicit_held:
        held = record(LocatorKind.PROJECT_RELATIVE, earlier, "b")
        records[held.locator.key] = held
    session = SimpleNamespace(
        _records=dict(records),
        _destinations={key: earlier for key in records},
        _bindings={key: ["pkg", "sig"] for key in records},
        _physical_keys={earlier: shared.locator.key},
        _history=ReceiptHistory({shared.locator.key: ["sha256:" + "c" * 64]}),
        _written={},
    )

    move_to_root_explicit_key(session, shared.locator.key, "/roots/second/opencode/agents/a.md")

    explicit = record(LocatorKind.PROJECT_RELATIVE, earlier, "a").locator.key
    if explicit_held:
        assert session._records == records
    else:
        assert shared.locator.key not in session._records
        assert session._records[explicit].content_hash == shared.content_hash
        assert session._destinations == {explicit: earlier}
        assert session._physical_keys[earlier] == explicit
        assert session._history.payload([explicit]) == {explicit: ["sha256:" + "c" * 64]}
