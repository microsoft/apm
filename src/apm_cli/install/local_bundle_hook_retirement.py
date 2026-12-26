"""Track shared sidecar changes outside hook registration during a bundle install."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_changed_sidecars: ContextVar[dict[str, str] | None] = ContextVar("changed_sidecars", default=None)


@contextmanager
def collect_changed_sidecars() -> Iterator[dict[str, str]]:
    """Map each target's hook folder to the sidecar changed by retirement or Canvas."""
    paths: dict[str, str] = {}
    token = _changed_sidecars.set(paths)
    try:
        yield paths
    finally:
        _changed_sidecars.reset(token)


def record_sidecar_change(root_dir: str, filename: str) -> None:
    """Use the same display paths as per-file hook registration."""
    if (paths := _changed_sidecars.get()) is not None:
        paths[f"{root_dir}/hooks/"] = f"{root_dir}/{filename}"
