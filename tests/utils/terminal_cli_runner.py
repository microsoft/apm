"""A ``CliRunner`` whose stdin is a terminal: the I/O boundary for prompt cells.

``CliRunner`` pipes ``input=`` into ``sys.stdin``, which reports
``isatty() == False``. Commands that run unattended without a terminal (``apm
init`` never prompts on a pipe) then skip the prompt a cell means to drive.
This runner marks the installed stdin stream as a terminal and leaves the
answers to ``input=``; no APM symbol is patched.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from typing import Any

from click.testing import CliRunner


class TerminalCliRunner(CliRunner):
    """Inside ``invoke``, ``sys.stdin.isatty()`` is True, as on a developer's terminal."""

    @contextlib.contextmanager
    def isolation(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        with super().isolation(*args, **kwargs) as streams:
            sys.stdin.isatty = lambda: True  # type: ignore[method-assign]
            yield streams
