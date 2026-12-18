"""A dry-run preview refuses to start a process: a child's writes are invisible to it (#5541)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.integration import write_seam

pytestmark = [pytest.mark.integration, pytest.mark.component, pytest.mark.promise("P-INV-I5")]


@pytest.mark.parametrize("spawn", ["subprocess", "os-system"])
def test_a_process_spawn_while_previewing_raises_and_runs_nothing(
    tmp_path: Path, spawn: str
) -> None:
    written = tmp_path / "child.txt"
    child = [sys.executable, "-c", f"open({str(written)!r}, 'w')"]
    spawns = {
        "subprocess": lambda: subprocess.run(child, check=False),
        "os-system": lambda: os.system(subprocess.list2cmdline(child)),  # noqa: S605
    }

    with pytest.raises(write_seam.UnseamedPreviewWriteError, match="a process spawn"):
        with write_seam.previewing():
            spawns[spawn]()

    assert not written.exists()
    assert list(tmp_path.iterdir()) == []
