"""R189c: an unclaimed former-version twin is never refused, on every path spelling.

PROMISE: P-LAW-ownership.preserve_unowned -- uninstall keeps a user's copy of a
removed package's former hook entry and does not refuse over it, while a user's
own entry in that slot (running none of the package's scripts) still refuses.
"""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_exact_twin import unclaimed_twin

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_WIN = '"C:\\Users\\me\\.claude\\hooks\\p\\scripts\\p.sh"'
_POSIX = "bash /home/me/.claude/hooks/p/scripts/p.sh"


def _entry(command: str, owner: str | None = None) -> dict:
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    return {**entry, "_apm_source": owner} if owner else entry


@pytest.mark.parametrize("script", [_WIN, _POSIX], ids=["windows", "posix"])
def test_a_former_version_twin_is_unclaimed_and_a_users_own_entry_is_not(script: str) -> None:
    current = _entry(f"{script} v1.1", "p")  # v1.1, proven by its record
    twin = _entry(script)  # the user's copy of v1
    mine = _entry("bash ./tools/mine.sh")
    hooks = {"PreToolUse": [current, twin, mine]}
    sidecar = {"PreToolUse": [current]}

    assert unclaimed_twin("PreToolUse", twin, hooks, sidecar, "p")
    assert not unclaimed_twin("PreToolUse", mine, hooks, sidecar, "p")
    edited = {"PreToolUse": [twin, mine]}  # APM's entry is gone: its record claims the edit
    assert not unclaimed_twin("PreToolUse", twin, edited, sidecar, "p")
