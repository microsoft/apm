"""An interrupted lifecycle run never leaves its child's process group behind.

PROMISE: stopping a run (Ctrl-C, an outer ``timeout -s INT``) kills and reaps the CLI
child's whole process group, so a hung ``apm`` can never outlive pytest on a shared host
(#6859 review: a stopped red run left one spinning for 87 minutes).
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-test-harness-launch"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX process groups"),
]

# The child records its process group, starts a grandchild in it, and waits.
_CHILD = (
    "import os, subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
    "open(sys.argv[1], 'w').write(str(os.getpgrp()))\n"
    "time.sleep(20)\n"
)


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def test_an_interrupted_run_kills_the_whole_child_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "pgid"
    runner = ApmLifecycleRunner((sys.executable, "-c", _CHILD, str(marker)), timeout_seconds=60)

    def interrupt(_signum: int, _frame: object) -> None:
        if not marker.is_file() or not marker.read_text():
            signal.alarm(1)
            return
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGALRM, interrupt)
    signal.alarm(1)
    try:
        with pytest.raises(KeyboardInterrupt):
            runner.run((), cwd=tmp_path, env=dict(os.environ), scenario_id="interrupted")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    pgid = int(marker.read_text())

    deadline = time.monotonic() + 5
    while _group_alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.1)
    alive = _group_alive(pgid)
    if alive:
        os.killpg(pgid, signal.SIGKILL)
    assert not alive, f"process group {pgid} outlived the interrupted run"
