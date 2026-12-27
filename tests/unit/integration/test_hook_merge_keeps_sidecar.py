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


def test_a_linked_sidecar_is_named_once_when_replaced(tmp_path: Path) -> None:
    """#7818: replacing a symlinked apm-hooks.json prints one [i] line; a regular file none."""
    sidecar = tmp_path / ".claude" / "apm-hooks.json"
    sidecar.parent.mkdir()
    shared = tmp_path / "shared.json"
    shared.write_text("{}\n", "utf-8")
    sidecar.symlink_to(shared)

    keeps = MergeKeeps()
    keeps.write_sidecar(_hooks(), sidecar, tmp_path, False)

    assert not sidecar.is_symlink()
    assert "acme/guard" in sidecar.read_text("utf-8")
    assert shared.read_text("utf-8") == "{}\n"

    lines: list[str] = []

    class _Diag:
        def info(self, message, package=None):
            lines.append(message)

        def warn(self, message, package=None):
            lines.append(message)

    class _Integrator:
        def _get_package_name(self, package_info, project_root):
            return "acme/guard"

    class _Target:
        root_dir = ".claude"

    keeps.warn(_Diag(), _Integrator(), None, tmp_path, _Target(), sidecar.parent / "settings.json")
    assert lines == [
        ".claude/apm-hooks.json was a symbolic link; install replaced it with a regular file"
    ]
    assert lines[0].isascii()

    control = MergeKeeps()
    control.write_sidecar(_hooks(), sidecar, tmp_path, False)
    lines.clear()
    control.warn(
        _Diag(), _Integrator(), None, tmp_path, _Target(), sidecar.parent / "settings.json"
    )
    assert lines == []
