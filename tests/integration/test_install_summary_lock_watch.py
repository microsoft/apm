"""The install summary learns of a lockfile write from its write owner, never by reading it (#7112).

``InstallLogger.watching_lockfile`` keeps only the path; the summary asks
``deps/lockfile_write_authority`` whether this command committed, staged or removed
it. No lockfile byte is read, so a FIFO at the lock's path never blocks it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.deps.lockfile import LockFile
from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _summary(logger: InstallLogger) -> str:
    with (
        patch("apm_cli.core.command_logger._rich_success") as success,
        patch("apm_cli.core.command_logger._rich_info") as info,
    ):
        logger.install_summary(apm_count=0, mcp_count=0)
    return " ".join(str(call.args[0]) for call in (*success.call_args_list, *info.call_args_list))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a POSIX FIFO")
def test_a_fifo_at_the_lock_path_never_blocks_the_watch_or_the_summary(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "apm.lock.yaml")
    script = textwrap.dedent(
        f"""
        from pathlib import Path
        from apm_cli.core.command_logger import InstallLogger

        logger = InstallLogger()
        logger.watching_lockfile(Path({str(tmp_path)!r}))
        logger.install_summary(apm_count=0, mcp_count=0)
        """
    )

    try:
        done = subprocess.run(
            (sys.executable, "-c", script), capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the install summary blocked on a FIFO lockfile: {exc}")

    assert done.returncode == 0, done.stderr


def test_a_lock_write_this_command_staged_reads_as_an_update(tmp_path: Path) -> None:
    logger = InstallLogger()
    logger.watching_lockfile(tmp_path)

    with lockfile_write_scope(LockfileWriter.INSTALL):
        LockFile().write(tmp_path / "apm.lock.yaml")
        shown = _summary(logger)

    assert "Updated apm.lock.yaml" in shown, shown
    assert "No changes" not in shown, shown


def test_no_lock_write_still_reads_as_no_changes(tmp_path: Path) -> None:
    logger = InstallLogger()
    logger.watching_lockfile(tmp_path)

    with lockfile_write_scope(LockfileWriter.INSTALL):
        shown = _summary(logger)

    assert "Updated apm.lock.yaml" not in shown, shown
    assert "No changes" in shown, shown
