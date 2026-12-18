"""A failed command's undo of its own exclude lines (S-H2-3, #6980 review).

The pre-write cover adds a personal file's line to this worktree's exclude block before
the file's bytes land (Law C). When the command fails, the deploy journal removes the
files first, then the undo drops only the lines this command added, and only for files
that are gone: a file whose restore failed or was skipped keeps its line.

A unit cell on purpose: end to end, the journal's removal cannot be made to fail
(robust_rmtree repairs a read-only folder, and an edited personal file is removed too),
so the failed-restore path is driven here, at the undo the journal runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.deploy_undo import run_undo
from apm_cli.install.overlay_exclude import BLOCK_END, BLOCK_START, arm_cover_undo, block_key
from apm_cli.integration import write_seam

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_a_file_the_failed_command_could_not_remove_keeps_its_exclude_line(tmp_path: Path) -> None:
    worktree = tmp_path / "repo"
    exclude = worktree / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True)
    exclude.write_text("*.log\n", encoding="utf-8")
    state = {"located": (exclude, worktree), "paths": {"kept.md", "gone.md"}}

    def recorder(*_args, **_kwargs) -> None:
        return None

    write_seam.listen(recorder, journal="journal-token")
    try:
        assert arm_cover_undo(worktree, state)
    finally:
        write_seam.stop_listening(recorder)
    key = block_key(worktree)
    exclude.write_text(  # what the cover wrote, before the bytes landed
        f"*.log\n{BLOCK_START}{key}\n/gone.md\n/kept.md\n{BLOCK_END}{key}\n", encoding="utf-8"
    )
    (worktree / "kept.md").write_text("its restore failed\n", encoding="utf-8")

    run_undo("journal-token")  # the journal restored what it could

    assert exclude.read_text(encoding="utf-8") == (
        f"*.log\n{BLOCK_START}{key}\n/kept.md\n{BLOCK_END}{key}\n"
    )
