"""Undo actions bound to the listening deploy journal (S-H2-3, #6980 review).

A command's own edit to a file other writers share (a personal-overlay block) is
undone line by line once the journal has restored every path it recorded, so the
journal never byte-restores the whole shared file. Held in memory only: a killed
run leaves what its next publish settles (#6608).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from apm_cli.integration import write_seam

_undo: dict[str, list[Callable[[], None]]] = {}
_guard = threading.Lock()


def after_undo(action: Callable[[], None]) -> bool:
    """Run *action* once the listening deploy journal has restored every path it
    recorded (a failed or uncommitted command); ``False`` when none listens."""
    token = write_seam.active_journal()
    if token is None:
        return False
    with _guard:
        _undo.setdefault(token, []).append(action)
    return True


def run_undo(token: str) -> None:
    """Run the actions bound to journal *token*, once, after its restore."""
    with _guard:
        actions = _undo.pop(token, [])
    for action in actions:
        action()


def drop_undo(token: str) -> None:
    """Forget journal *token*'s undo actions: its writes stand."""
    with _guard:
        _undo.pop(token, None)
