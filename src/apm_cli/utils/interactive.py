"""The one owner of interactive questions (#6802).

Every question APM asks in a terminal (a yes/no confirmation, a typed value)
goes through this module, which pauses any live progress display for the
duration of the question and resumes it afterwards. A live display repaints
on a timer; left running, it erases the question line and the command looks
hung while it waits for an answer the user cannot see.

A live display registers itself with :func:`register_live_display` while it
may paint and must provide ``suspend()`` and ``resume()``.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from typing import Any, Protocol


class LiveDisplay(Protocol):
    def suspend(self) -> None: ...

    def resume(self) -> None: ...


_LOCK = threading.Lock()
_DISPLAYS: list[LiveDisplay] = []


def register_live_display(display: LiveDisplay) -> None:
    """Record *display* as one that must pause while a question is asked."""
    with _LOCK:
        if display not in _DISPLAYS:
            _DISPLAYS.append(display)


def unregister_live_display(display: LiveDisplay) -> None:
    with _LOCK:
        if display in _DISPLAYS:
            _DISPLAYS.remove(display)


@contextlib.contextmanager
def question_visible() -> Iterator[None]:
    """Pause every registered live display while the body asks its question."""
    with _LOCK:
        displays = list(_DISPLAYS)
    for display in displays:
        display.suspend()
    try:
        yield
    finally:
        for display in reversed(displays):
            display.resume()


def confirm(text: str, **kwargs: Any) -> bool:
    """``click.confirm`` with every live display paused."""
    import click

    with question_visible():
        return click.confirm(text, **kwargs)


def prompt(text: str, **kwargs: Any) -> Any:
    """``click.prompt`` with every live display paused."""
    import click

    with question_visible():
        return click.prompt(text, **kwargs)


def rich_confirm(text: str, **kwargs: Any) -> bool:
    """``rich.prompt.Confirm.ask`` with every live display paused."""
    from rich.prompt import Confirm

    with question_visible():
        return Confirm.ask(text, **kwargs)


def rich_prompt(text: str, **kwargs: Any) -> str:
    """``rich.prompt.Prompt.ask`` with every live display paused."""
    from rich.prompt import Prompt

    with question_visible():
        return Prompt.ask(text, **kwargs)
