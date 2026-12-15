"""Whether a SIGTERM asked this process to stop (#6457).

``cli._interrupt_on_sigterm`` records the request here, and the
``KeyboardInterrupt`` it raises takes the Ctrl+C rollback path. Python drops
that exception when the signal lands in a ``__del__`` finalizer or a weakref
callback ("Exception ignored in ..."), so the install would keep running.
Install calls :func:`raise_if_terminated` at each phase boundary and at the
lockfile commit point, before the journals are marked, which raises the
interrupt again at the next safe point. Reading the flag costs no syscall.
"""

from __future__ import annotations

_requested = False


def request_termination() -> None:
    """Record that SIGTERM asked this process to stop, then raise ``KeyboardInterrupt``."""
    global _requested
    _requested = True
    raise KeyboardInterrupt


def raise_if_terminated() -> None:
    """Raise ``KeyboardInterrupt`` again once a SIGTERM was requested, even if it was dropped."""
    if _requested:
        raise KeyboardInterrupt


def _forget_termination_request() -> None:
    """Clear the request; one CLI process never does, a test worker runs many."""
    global _requested
    _requested = False
