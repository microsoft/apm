"""Whether a SIGTERM asked this process to stop (#6457).

``cli._interrupt_on_sigterm`` records the request here, and the
``KeyboardInterrupt`` it raises takes the Ctrl+C rollback path. Python drops
that exception when the signal lands in a ``__del__`` finalizer or a weakref
callback ("Exception ignored in ..."), so the install would keep running.
Install calls :func:`raise_if_terminated` at each safe point before anything
durable, which raises the interrupt again there. Once a write scope's lockfile
is on disk (:func:`note_durable_commit`) a rollback would leave the lockfile,
deployed files and manifest disagreeing: until the next write scope opens a
SIGTERM is deferred, the command and its transaction finish, and
:func:`raise_deferred_termination` raises it as the CLI context closes, so
Click's own Ctrl+C handler gives the exit code a delivered SIGTERM gives.
Reading the flags costs no syscall.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress


def _adopt_early_request() -> bool:
    """A SIGTERM that landed while this module was importing.

    The CLI's handler marks it on the ``apm_cli`` package (never ``__main__``).
    """
    package = sys.modules.get("apm_cli")
    early = bool(getattr(package, "_sigterm_before_owner", False))
    if early:
        package._sigterm_before_owner = False
    return early


_requested = False
_durable = False
_deferred = False
_held = False


def request_termination() -> None:
    """Record that SIGTERM asked this process to stop; raise ``KeyboardInterrupt`` unless committed."""
    global _requested, _deferred
    _requested = True
    if _durable:
        _deferred = True
        return
    if not _held:
        raise KeyboardInterrupt


def raise_if_terminated() -> None:
    """Raise ``KeyboardInterrupt`` again once a SIGTERM was requested, even if it was dropped.

    After a lockfile commit nothing rolls back any more, so this does nothing.
    """
    if _requested and not (_durable or _deferred):
        raise KeyboardInterrupt


def note_durable_commit() -> None:
    """The lockfile is on disk: until the next scope opens a SIGTERM finishes instead of rolling back."""
    global _durable, _deferred
    _durable = True
    _deferred = _deferred or _requested


@contextmanager
def termination_held() -> Iterator[None]:
    """A SIGTERM inside only records itself; the caller's next safe point raises it."""
    global _held
    _held = True
    try:
        yield
    finally:
        _held = False


def close_durable_window() -> None:
    """A write scope opens: a previous scope's commit and deferral do not cover this one.

    A SIGTERM the previous scope deferred stays requested, so this scope's safe
    points raise it before it publishes anything.
    """
    global _durable, _deferred
    _durable = False
    _deferred = False


def note_interrupt_handled() -> None:
    """A command stopped on the interrupt by design (``compile --watch``): nothing is left to raise."""
    global _requested
    _requested = False


def commit_durable() -> bool:
    """Whether a lockfile commit is on disk: an interrupt now lets the command finish (#6519)."""
    return _durable


def termination_deferred() -> bool:
    """Whether a SIGTERM waits for the committed command to finish: start no more user code."""
    return _deferred


def raise_deferred_termination() -> None:
    """The command finished: a SIGTERM it deferred or dropped ends it as interrupted.

    A failure already on its way out (an interrupt, an error or a non-zero exit)
    keeps its own exit code; a successful exit becomes the interrupt. The next
    command starts clean.
    """
    requested = _requested
    _forget_termination_request()
    if requested and not _failing(sys.exc_info()[1]):
        raise KeyboardInterrupt


def _failing(error: BaseException | None) -> bool:
    if error is None:
        return False
    return getattr(error, "exit_code", getattr(error, "code", 1)) not in (0, None)


def _forget_termination_request() -> None:
    """Clear the request; one CLI process never does, a test worker runs many."""
    global _requested, _durable, _deferred, _held
    _requested = False
    _durable = False
    _deferred = False
    _held = False
    _adopt_early_request()


def interrupt_early(signum: int, frame: object) -> None:
    """Ctrl+C before the CLI routes it (#7274): recorded, so one Python drops inside an
    import-lock callback is raised again at the next safe point or as the command ends."""
    request_termination()


def quiet_dropped_interrupt(unraisable: object) -> None:
    """A ``KeyboardInterrupt`` Python could not raise prints nothing: it is recorded (#7235)."""
    if not isinstance(getattr(unraisable, "exc_value", None), KeyboardInterrupt):
        sys.__unraisablehook__(unraisable)


def route_interrupt_early() -> None:
    """The entrypoint's first step (#7274): Ctrl+C is recorded from here on, only while
    Python's own handler holds it (an ignored SIGINT stays ignored). No file syscall."""
    import signal

    with suppress(ValueError, OSError):
        if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            signal.signal(signal.SIGINT, interrupt_early)
            sys.unraisablehook = quiet_dropped_interrupt


# Last, so a SIGTERM that landed at any point of this module's import is adopted (#6457).
if _adopt_early_request():
    _requested = True
