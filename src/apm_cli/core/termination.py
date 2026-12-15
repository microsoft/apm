"""Whether a SIGTERM asked this process to stop (#6457).

``cli._interrupt_on_sigterm`` records the request here, and the
``KeyboardInterrupt`` it raises takes the Ctrl+C rollback path. Python drops
that exception when the signal lands in a ``__del__`` finalizer or a weakref
callback ("Exception ignored in ..."), so the install would keep running.
Install calls :func:`raise_if_terminated` at each safe point before anything
durable, which raises the interrupt again there. Once the lockfile is on disk
(:func:`note_durable_commit`) the install is committed and a rollback would
leave the lockfile, deployed files and manifest disagreeing: the run then
finishes, and :func:`exit_if_terminated` still exits as interrupted. Reading
the flags costs no syscall.
"""

from __future__ import annotations

_requested = False
_durable = False


def request_termination() -> None:
    """Record that SIGTERM asked this process to stop, then raise ``KeyboardInterrupt``."""
    global _requested
    _requested = True
    raise KeyboardInterrupt


def raise_if_terminated() -> None:
    """Raise ``KeyboardInterrupt`` again once a SIGTERM was requested, even if it was dropped.

    After the lockfile commit nothing rolls back any more, so this does nothing.
    """
    if _requested and not _durable:
        raise KeyboardInterrupt


def note_durable_commit() -> None:
    """The lockfile is on disk: from here a SIGTERM finishes the run instead of rolling back."""
    global _durable
    _durable = True


def exit_if_terminated() -> None:
    """Exit as an interrupted command (Click's code 1) if SIGTERM asked to stop."""
    if _requested:
        raise SystemExit(1)


def _forget_termination_request() -> None:
    """Clear the request; one CLI process never does, a test worker runs many."""
    global _requested, _durable
    _requested = False
    _durable = False
