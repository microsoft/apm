"""A target root a command selected stays selected for that command (#6403, #7022 review).

Lazy roots: inside a command make_target_root only records the root; the first
write creates it. If an overlapping programmatic install or a lifecycle script's
forget dropped that record, every writer after it would skip the target silently.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope
from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    make_target_root,
    target_root_reachable,
    target_root_selected,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _overlap_on_another_thread() -> None:
    def run() -> None:
        with invocation_scope():
            pass

    worker = threading.Thread(target=run)
    worker.start()
    worker.join()


@pytest.mark.parametrize("interruption", ["overlapping-scope", "mid-command-forget"])
def test_a_selected_target_root_stays_selected_for_its_command(
    tmp_path: Path, interruption: str
) -> None:
    with invocation_scope():
        make_target_root(tmp_path / ".claude")
        if interruption == "overlapping-scope":
            _overlap_on_another_thread()
        else:
            forget_invocation_memos()

        assert target_root_reachable(tmp_path, KNOWN_TARGETS["claude"])
        assert not target_root_reachable(tmp_path, KNOWN_TARGETS["cursor"])
    assert not (tmp_path / ".claude").exists()


def test_a_target_root_selection_ends_with_its_command(tmp_path: Path) -> None:
    with invocation_scope():
        make_target_root(tmp_path / ".claude")
    with invocation_scope():
        assert not target_root_selected(tmp_path / ".claude")
    assert not target_root_selected(tmp_path / ".claude")
