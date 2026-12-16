"""MergeKeeps.write_sidecar reports whether the sidecar's bytes changed (#6756)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration import write_seam
from apm_cli.integration.hook_merge_keeps import MergeKeeps

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _hooks() -> dict:
    """Fresh merged hooks: writing the sidecar strips their ownership markers in place."""
    return {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "./guard.sh"}],
                "_apm_source": "acme/guard",
            }
        ]
    }


def test_a_preview_reports_no_change_for_a_sidecar_that_does_not_exist(tmp_path: Path) -> None:
    """A preview writes nothing: an absent sidecar stays absent and is not a change."""
    sidecar = tmp_path / ".claude" / "apm-hooks.json"
    sidecar.parent.mkdir()

    with write_seam.previewing():
        changed = MergeKeeps().write_sidecar(_hooks(), sidecar, tmp_path, False)

    assert changed is False
    assert not sidecar.exists()


def test_a_written_sidecar_reports_its_change_once(tmp_path: Path) -> None:
    sidecar = tmp_path / ".claude" / "apm-hooks.json"
    sidecar.parent.mkdir()

    first = MergeKeeps().write_sidecar(_hooks(), sidecar, tmp_path, False)
    again = MergeKeeps().write_sidecar(_hooks(), sidecar, tmp_path, False)

    assert (first, again) == (True, False)
    assert "acme/guard" in sidecar.read_text("utf-8")
