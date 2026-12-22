"""The measured-budget helper's option fallback (#7139)."""

from __future__ import annotations

import faulthandler
import signal
import sys
import threading
import time

import pytest

from tests.utils.measured_budget import EMERGENCY_MARGIN_S, exit_on_timeout, measured_budget

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-architecture-linter-performance")]


def test_an_unregistered_exit_on_timeout_option_reads_as_false() -> None:
    """Pytest versions before ``faulthandler_exit_on_timeout`` raise ValueError from
    getini; the budget treats the option as off there (#7139, as #7122)."""

    class _OlderPytest:
        def getini(self, name: str) -> object:
            raise ValueError(f"unknown configuration value: {name!r}")

    class _NewerPytest:
        def getini(self, name: str) -> object:
            return True

    assert exit_on_timeout(_OlderPytest()) is False  # type: ignore[arg-type]
    assert exit_on_timeout(_NewerPytest()) is True  # type: ignore[arg-type]


class _Config:
    """A pytest config with a 600 s shard faulthandler timeout and the given stash."""

    def __init__(self, stash: dict) -> None:
        self.stash = stash

    def getini(self, name: str) -> object:
        return {"faulthandler_timeout": 600, "faulthandler_exit_on_timeout": False}[name]


@pytest.mark.parametrize("pytest_shape", ["stream-key", "no-stream-key", "no-module"])
def test_the_emergency_deadline_needs_pytest_faulthandler_stream(
    monkeypatch: pytest.MonkeyPatch, pytest_shape: str
) -> None:
    """The re-arm reads pytest's private stderr stash key. Where that key or its module
    is missing (another pytest), the budgeted step still runs and the shard's own
    deadline stays; where it exists, faulthandler is re-armed to budget + margin (#7139)."""
    from _pytest.faulthandler import fault_handler_stderr_fd_key

    armed: list[tuple[float, object]] = []
    monkeypatch.setattr(
        faulthandler,
        "dump_traceback_later",
        lambda seconds, file=None, exit=False: armed.append((seconds, file)),
    )
    stash = {fault_handler_stderr_fd_key: 2} if pytest_shape == "stream-key" else {}
    if pytest_shape == "no-module":
        monkeypatch.setitem(sys.modules, "_pytest.faulthandler", None)
    ran = []

    with measured_budget(_Config(stash), 900, "The probe step", issue="#7139", work="its work"):
        ran.append(pytest_shape)

    assert ran == [pytest_shape]
    assert armed == ([(900 + EMERGENCY_MARGIN_S, 2)] if pytest_shape == "stream-key" else [])


def test_without_an_alarm_the_budget_is_checked_when_the_step_returns() -> None:
    """Where no SIGALRM watchdog can run (Windows, a non-main thread), a step that
    returns past its budget still fails naming the budget (#7139)."""
    caught: list[BaseException] = []

    def _step() -> None:
        try:
            with measured_budget(_Config({}), 1, "The thread step", issue="#7139", work="it"):
                time.sleep(1.2)
        except BaseException as error:
            caught.append(error)

    worker = threading.Thread(target=_step)
    worker.start()
    worker.join(30)

    assert len(caught) == 1, caught
    assert "The thread step took 1 s, over its 1 s budget (#7139)" in str(caught[0])


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs a real-time timer")
def test_an_enclosing_real_time_timer_keeps_its_handler_and_remaining_time() -> None:
    """A budget nested in a running ITIMER_REAL timer restores that timer's handler and
    remaining deadline on exit, not a disarmed timer (#7139 review)."""

    def _outer(_signum, _frame) -> None:
        return None

    before = signal.signal(signal.SIGALRM, _outer)
    try:
        signal.setitimer(signal.ITIMER_REAL, 30)
        with measured_budget(_Config({}), 5, "The inner step", issue="#7139", work="it"):
            pass
        remaining, _ = signal.getitimer(signal.ITIMER_REAL)
        handler = signal.getsignal(signal.SIGALRM)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)

    assert handler is _outer
    assert 25 < remaining <= 30, remaining
