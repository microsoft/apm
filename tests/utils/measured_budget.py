"""A measured time budget for one slow test step (#7122, #7139).

A step whose CI wall time can pass the shard-wide ``faulthandler_timeout`` gets its own
budget, sized from measured CI durations (p95 x 1.25) and citing the issue that measured
it. A watchdog fails the step at its budget, naming it, so the worker lives on; the
faulthandler dump moves past budget + margin, as an emergency deadline only.
"""

from __future__ import annotations

import contextlib
import faulthandler
import signal
import threading
import time
from collections.abc import Iterator

import pytest

# faulthandler stays as an emergency deadline past the budget: the watchdog fails the
# step first, naming the budget, and the dump only covers a step it cannot stop.
EMERGENCY_MARGIN_S = 120


class _OverBudget(BaseException):
    """Raised in the step's thread at its budget; a BaseException, so no handler in the
    code under test can swallow it."""


def exit_on_timeout(config: pytest.Config) -> bool:
    """pytest's ``faulthandler_exit_on_timeout``; False where the option is not registered
    (older pytest, which ``pyproject.toml`` still allows)."""
    try:
        return bool(config.getini("faulthandler_exit_on_timeout"))
    except ValueError:
        return False


def _arm_emergency_deadline(config: pytest.Config, seconds: int) -> None:
    """Move this test's faulthandler dump past *seconds* when the shard's is sooner.

    The dump's stream is pytest's private stash key; a pytest without it keeps the
    shard's own deadline (the safe default) rather than erroring every budgeted step."""
    timeout = float(config.getini("faulthandler_timeout") or 0.0)
    if not 0 < timeout < seconds:
        return
    try:
        from _pytest.faulthandler import fault_handler_stderr_fd_key

        stderr = config.stash[fault_handler_stderr_fd_key]
    except (ImportError, KeyError):
        return
    faulthandler.dump_traceback_later(seconds, file=stderr, exit=exit_on_timeout(config))


def _over_budget_failure(what: str, spent: float, budget: int, issue: str, work: str) -> None:
    pytest.fail(
        f"{what} took {spent:.0f} s, over its {budget} s budget ({issue}): re-measure "
        f"the budget from CI durations or cut {work}"
    )


@contextlib.contextmanager
def measured_budget(
    config: pytest.Config, budget: int, what: str, *, issue: str, work: str
) -> Iterator[None]:
    """Run one step within *budget*: a watchdog fails it, naming the budget and *issue*,
    once the budget is spent (the worker lives on), and faulthandler only dumps past
    budget + margin. Where no alarm signal exists (Windows, a non-main thread) the
    budget is checked when the step returns. A real-time timer already running (an
    enclosing budget) gets its handler and its remaining time back on exit."""
    _arm_emergency_deadline(config, budget + EMERGENCY_MARGIN_S)
    started = time.monotonic()
    alarm = hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
    previous = None
    outer = (0.0, 0.0)
    if alarm:

        def _expired(_signum, _frame):
            raise _OverBudget

        previous = signal.signal(signal.SIGALRM, _expired)
        outer = signal.setitimer(signal.ITIMER_REAL, budget)
    try:
        yield
    except _OverBudget:
        _over_budget_failure(what, time.monotonic() - started, budget, issue, work)
    finally:
        if alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            if outer[0] > 0:
                # A deadline that passed meanwhile fires at once, never silently.
                remaining = max(outer[0] - (time.monotonic() - started), 1e-3)
                signal.setitimer(signal.ITIMER_REAL, remaining, outer[1])
    spent = time.monotonic() - started
    if spent > budget:
        _over_budget_failure(what, spent, budget, issue, work)
