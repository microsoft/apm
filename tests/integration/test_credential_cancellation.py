"""The interrupt latch stops every git credential child, started or not (#6949).

PROMISE: P-LAW-auth.credential_helper_never_outlives -- once the interrupt sweep
runs, no worker starts a credential child, a running one stops waiting, and the
sweep never reaps: the runner that started a child alone reaps it (source:
src/apm_cli/core/token_manager.py stop_live_credential_children).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

from apm_cli.core import token_manager
from apm_cli.core.token_manager import (
    CredentialFillCancelled,
    run_credential_command,
    stop_live_credential_children,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-auth.credential_helper_never_outlives"),
]

_SLEEP = [sys.executable, "-c", "import time; time.sleep(30)"]
# A child whose own child leaves its session and keeps the stderr pipe open.
_ESCAPING = [
    sys.executable,
    "-c",
    "import subprocess, sys, time;"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
    " start_new_session=True); time.sleep(30)",
]


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return run_credential_command(args, input="", timeout=30, env=os.environ)


def test_a_latched_command_starts_no_credential_child(monkeypatch: pytest.MonkeyPatch) -> None:
    stop_live_credential_children()
    started: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))

    with pytest.raises(CredentialFillCancelled):
        _run(_SLEEP)

    assert started == []


def test_a_child_started_while_the_sweep_ran_is_stopped_and_reaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sweep lands after Popen but before the child registers: it never saw the
    child, so registration reads the latch and the runner stops and reaps it."""
    real_popen = subprocess.Popen
    children: list[subprocess.Popen] = []

    def popen_then_sweep(*args, **kwargs):
        children.append(real_popen(*args, **kwargs))
        stop_live_credential_children()
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", popen_then_sweep)
    start = time.monotonic()

    with pytest.raises(CredentialFillCancelled):
        _run(_SLEEP)

    assert time.monotonic() - start < 5
    assert children[0].returncode is not None  # the runner reaped it
    assert set() == token_manager._LIVE_CREDENTIAL_CHILDREN


@pytest.mark.skipif(os.name == "nt", reason="the escaping descendant needs POSIX sessions")
def test_a_running_fill_stops_waiting_on_a_pipe_an_escaped_descendant_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome: list[BaseException | subprocess.CompletedProcess[str]] = []
    real_popen = subprocess.Popen
    children: list[subprocess.Popen] = []

    def recording_popen(*args, **kwargs):
        children.append(real_popen(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", recording_popen)

    def fill() -> None:
        try:
            outcome.append(_run(_ESCAPING))
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=fill)
    worker.start()
    deadline = time.monotonic() + 10
    while not token_manager._LIVE_CREDENTIAL_CHILDREN and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.5)  # the descendant has started and holds stderr
    stopped = time.monotonic()

    stop_live_credential_children()
    worker.join(10)

    assert not worker.is_alive()
    assert time.monotonic() - stopped < 5
    assert isinstance(outcome[0], CredentialFillCancelled), outcome
    assert children[0].returncode is not None  # stopped and reaped by its runner


@pytest.mark.skipif(os.name == "nt", reason="_waitpid_lock and zombies are POSIX")
def test_the_sweep_never_reaps_and_never_signals_a_child_being_reaped() -> None:
    """Runner alone reaps: the sweep leaves an exited child unreaped (its pid stays
    ours), and skips a child whose runner holds the reap lock."""
    exited = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    os.waitid(os.P_PID, exited.pid, os.WEXITED | os.WNOWAIT)  # exited, not reaped
    reaping = subprocess.Popen(_SLEEP, start_new_session=True)
    token_manager._LIVE_CREDENTIAL_CHILDREN.update({exited, reaping})
    try:
        with reaping._waitpid_lock:  # its runner is reaping right now
            stop_live_credential_children()
            assert exited.returncode is None  # the sweep did not reap it
        assert reaping.poll() is None  # and did not signal the one being reaped
    finally:
        token_manager._LIVE_CREDENTIAL_CHILDREN.difference_update({exited, reaping})
        reaping.kill()
        reaping.wait()
        exited.wait()
