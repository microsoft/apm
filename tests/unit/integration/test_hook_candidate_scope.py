"""An unmarked hook entry another owner's record claims is never this owner's candidate (R179)."""

from __future__ import annotations

import pytest

from apm_cli.integration.hook_candidate_scope import runs_another_owners_script

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _entry(command: str, owner: str | None = None) -> dict:
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    if owner:
        entry["_apm_source"] = owner
    return entry


_P = 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/p/scripts/p.sh"'
_K = 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/k/scripts/k.sh"'
_SIDECAR = {"PreToolUse": [_entry(_P, "_local/p"), _entry(_K, "_local/k")]}


@pytest.mark.parametrize(
    ("command", "markers", "expected"),
    [
        pytest.param(_P + " --strict", {"_local/k"}, True, id="edited-p-entry-is-not-ks"),
        pytest.param(_P + " --strict", {"_local/p"}, False, id="own-record-keeps-it-a-candidate"),
        pytest.param("bash ./tools/mine.sh", {"_local/k"}, False, id="unrecorded-stays-s2"),
        pytest.param("echo hi", {"_local/k"}, False, id="no-script-stays-s2"),
    ],
)
def test_runs_another_owners_script(command: str, markers: set[str], expected: bool) -> None:
    assert runs_another_owners_script("PreToolUse", _entry(command), _SIDECAR, markers) is expected
