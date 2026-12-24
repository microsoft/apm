"""Track sidecars changed by hook retirement for the local bundle install summary."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_retired_sidecars: ContextVar[list[str] | None] = ContextVar("retired_sidecars", default=None)


@contextmanager
def collect_retired_sidecars() -> Iterator[list[str]]:
    """Collect changes from both the scope trust check and the bundle deploy."""
    paths: list[str] = []
    token = _retired_sidecars.set(paths)
    try:
        yield paths
    finally:
        _retired_sidecars.reset(token)


def record_retired_sidecar(path: str) -> None:
    """Record a changed sidecar only while a bundle install is collecting paths."""
    if (paths := _retired_sidecars.get()) is not None:
        paths.append(path)
