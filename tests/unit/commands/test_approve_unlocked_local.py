"""An ``apm_modules/_local`` approve cannot read is not the folder of path dependencies (#7912)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.commands.approve_unlocked import expands_local

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
@pytest.mark.parametrize(
    "mode", [0o000, 0o111, 0o444], ids=["no-access", "search-only", "read-only"]
)
def test_an_unreadable_local_folder_does_not_expand(tmp_path: Path, mode: int) -> None:
    """Red on beed596d as a non-root user: PermissionError (no-access, read-only) or True
    (search-only, whose listing then fails in the caller)."""
    local = tmp_path / "_local"
    (local / "pkg").mkdir(parents=True)
    local.chmod(mode)
    try:
        assert expands_local(local) is False
    finally:
        local.chmod(0o755)


def test_a_readable_local_folder_still_expands(tmp_path: Path) -> None:
    """Control: the folder of path dependencies expands as before."""
    (tmp_path / "_local" / "pkg").mkdir(parents=True)
    assert expands_local(tmp_path / "_local") is True
